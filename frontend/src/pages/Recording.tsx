// Gravar live: o programa grava a live em partes, enquanto ela acontece. Dois modos:
// - "Link da live" (padrão): o programa toca a live num player escondido, como um espectador, e grava o que toca.
//   Roda em segundo plano, sem som no PC; o Clipador só precisa estar aberto (pode ficar minimizado ou na bandeja).
// - "Tela ou janela": captura a tela e o som do computador (o modo antigo).
// Cada parte que termina já vira vídeo no pipeline; F8 (em qualquer programa) marca um lance para cortar.
// A gravação em si roda no processo principal (desktop/src/recorder.js): esta tela só a comanda e mostra.
// Contrato entre motor, programa e painel: docs/gravacao-contrato-v2.md.
import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, api, errorMessage, type LiveSession, type Project } from "../api";
import { useConfirm, useToast } from "../components/Feedback";
import { Icon } from "../components/Icon";
import { RecordingClock } from "../components/RecordingClock";
import { Badge, Button, ButtonLink, Checkbox, Empty, Field, Kbd, LoadError, Notice, PageHeader, Panel, Segmented, Select, Skeleton, Switch, TextInput } from "../components/ui";
import {
  desktop,
  desktopError,
  type CaptureCrop,
  type CaptureSource,
  type MarkPreset,
  type RecordingPlayer,
  type MarkResult,
  type RecordingDisk,
  type RecordingQuality,
  type RecordingState,
} from "../desktop";
import { fmtBytes, fmtClock, fmtDateTime, fmtTime } from "../format";
import { usePolling } from "../hooks/usePolling";
import { shortcutsOf, useRecorder } from "../hooks/useRecorder";
import { AreaPicker } from "./recording/AreaPicker";
import { HealthBlock } from "./recording/Health";
import { LiveClips } from "./recording/LiveClips";
import { QuickLabelButtons, QUICK_LABELS, labelKeys } from "./recording/QuickLabels";
import { ChatSuggestions, MarkList, SegmentList, SessionDetail } from "./recording/SessionDetail";
import {
  MARK_PRESETS,
  START_CANCELLED,
  chatCount,
  chatSuggestions,
  countedMarks,
  fmtHours,
  isLinkLive,
  isResumable,
  parseLiveLink,
  PLATFORM_NAME,
  PLATFORM_OF,
  partsProgress,
  pendingWork,
  projectTwitch,
  twitchLogin,
} from "./recording/shared";
import { SourceGrid, SourcePickerDialog } from "./recording/SourcePicker";

// mbps: o mesmo do gravador (desktop/src/recorder.js); com área da live a captura é maior e ganha mais bits
const QUALITY: { value: RecordingQuality; label: string; mbps: number }[] = [
  { value: "1080p30", label: "1080p a 30 qps (recomendado)", mbps: 8 },
  { value: "1080p60", label: "1080p a 60 qps (jogo rápido)", mbps: 12 },
  { value: "720p30", label: "720p a 30 qps (economiza disco)", mbps: 5 },
];
const MAX_MBPS = 20; // teto do gravador (recorder-page.js)

/** Disco por hora (GB) no pior caso (imagem sempre em movimento), como o gravador calcula os bits. */
function gbPerHour(mbps: number, crop: CaptureCrop | null) {
  const bits = Math.min(MAX_MBPS, mbps / (crop ? crop.w * crop.h : 1));
  return bits * 0.45;
}
const fmtGb = (gb: number) => gb.toLocaleString("pt-BR", { maximumFractionDigits: 1 });

const PARTS = [
  { value: "300", label: "5 minutos" },
  { value: "600", label: "10 minutos (recomendado)" },
  { value: "900", label: "15 minutos" },
  { value: "1200", label: "20 minutos" },
];

const CROP_KEY = "clipador.gravar.area";
const MODE_KEY = "clipador.gravar.modo";
const LINK_KEY = "clipador.gravar.link";
type SourceMode = "link" | "screen";

/** Preferências pequenas deste computador (o último modo e o último link). Sem armazenamento, valem os padrões. */
function readPref(key: string): string {
  try {
    return localStorage.getItem(key) || "";
  } catch {
    return "";
  }
}
function writePref(key: string, value: string) {
  try {
    localStorage.setItem(key, value);
  } catch {
    // não é essencial
  }
}
const DEFAULT_CROP: CaptureCrop = { x: 0.05, y: 0.08, w: 0.7, h: 0.75 };

/** Última área usada neste computador (o mesmo streamer costuma ficar no mesmo lugar da tela). */
function savedCrop(): CaptureCrop {
  try {
    const c = JSON.parse(localStorage.getItem(CROP_KEY) || "null");
    if (c && ["x", "y", "w", "h"].every((k) => typeof c[k] === "number") && c.w >= 0.1 && c.h >= 0.1) return c;
  } catch {
    // sem armazenamento local: usa o padrão
  }
  return DEFAULT_CROP;
}
function saveCrop(crop: CaptureCrop) {
  try {
    localStorage.setItem(CROP_KEY, JSON.stringify(crop));
  } catch {
    // não é essencial
  }
}

function overlapFor(segmentSeconds: number) {
  // o mesmo cálculo do backend (api/lives.py): cobre um momento marcado inteiro (1 min antes + 20 s depois)
  return Math.min(120, Math.max(90, Math.floor(segmentSeconds / 5)));
}

function defaultTitle() {
  const d = new Date();
  return `Live de ${d.toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" })}`;
}

/** O backend não guarda a qualidade escolhida: 60 qps volta como 1080p60, o resto como 1080p30. */
const qualityOf = (live: LiveSession): RecordingQuality => (live.capture?.fps === 60 ? "1080p60" : "1080p30");

/** Gravação encerrada que o painel "Live encerrada" já deixou de mostrar (vale enquanto o programa está aberto). */
let dismissedEnded: number | null = null;

export function RecordingPage() {
  const toast = useToast();
  const { state, receivedAt } = useRecorder();
  // o histórico consulta sempre no ritmo lento: durante a gravação quem atualiza rápido é o painel da live
  const lives = usePolling(() => api.lives(), []);
  const [dismissed, setDismissed] = useState<number | null>(dismissedEnded);
  const [resuming, setResuming] = useState<LiveSession | null>(null);
  const [resumingLink, setResumingLink] = useState(false);

  const dismiss = useCallback((id: number | null) => {
    dismissedEnded = id;
    setDismissed(id);
  }, []);

  if (!desktop) {
    return (
      <div className="stack-lg">
        <PageHeader title="Gravar live" />
        <Empty icon="record" title="Disponível só no programa para Windows">
          A gravação toca a live dentro do programa (ou captura a tela), o que só o Clipador instalado consegue fazer.
        </Empty>
      </div>
    );
  }
  const active = state.status !== "idle";
  const endedId = !active && state.last && state.last.sessionId !== dismissed ? state.last.sessionId : null;
  const resumable = (lives.data ?? []).filter((l) => isResumable(l) && l.id !== state.sessionId);

  // gravação pelo link: continua direto no mesmo link (não há janela para escolher)
  async function requestResume(live: LiveSession) {
    if (!isLinkLive(live)) return setResuming(live);
    if (resumingLink) return;
    setResumingLink(true);
    try {
      await resume(live, null);
    } finally {
      setResumingLink(false);
    }
  }

  async function resume(live: LiveSession, source: CaptureSource | null) {
    if (!desktop) return;
    try {
      // o programa chama POST /resume no motor e continua do trecho e do relógio que ele devolve;
      // se a captura não começar, ele mesmo devolve a sessão ao estado "interrompida"
      const st = await desktop.resumeRecording({
        sessionId: live.id,
        ...(source ? { sourceId: source.id } : { sourceUrl: live.capture.url }),
        sourceName: source ? source.name : live.source_label,
        title: live.title,
        segmentSeconds: live.segment_seconds,
        overlapSeconds: live.overlap_seconds || overlapFor(live.segment_seconds),
        quality: qualityOf(live),
        crop: source ? live.capture?.crop ?? null : null,
      });
      setResuming(null);
      dismiss(live.id);
      toast.ok(`Gravação continuada a partir de ${fmtClock(st.elapsed ?? live.elapsed)}.`);
    } catch (e) {
      toast.error(desktopError(e));
    } finally {
      void lives.reload();
    }
  }

  return (
    <div className="stack-lg">
      <PageHeader
        title="Gravar live"
        description="Grava a live enquanto ela acontece e já corta cada parte que termina."
        help={
          <>
            Pelo link, o Clipador abre a live num player escondido dentro do programa, como um espectador, e grava o
            que toca: pode minimizar o Clipador e deixar o PC sem som. Pela tela, ele grava a tela ou a janela escolhida
            e o som do computador. Nos dois modos a live é gravada em partes que se sobrepõem um pouco
            (nenhum lance fica dividido entre duas partes). Assim que uma parte termina, ela passa pela transcrição,
            análise e seleção como qualquer vídeo da biblioteca. <Kbd>F8</Kbd> funciona em qualquer programa: o
            Clipador guarda o minuto anterior e os 20 segundos seguintes. O recorte começa uns 30 s depois da marca e o
            corte fica pronto em alguns minutos. <Kbd>Shift+F8</Kbd> marca um lance curto (30 s antes),{" "}
            <Kbd>Ctrl+F8</Kbd> um lance longo (3 min antes) e <Kbd>Ctrl+Shift+F8</Kbd> desfaz a última marca.
          </>
        }
      />
      {active ? (
        <LivePanel state={state} receivedAt={receivedAt} onStopped={lives.reload} onCancelled={(id) => dismiss(id)} />
      ) : endedId != null ? (
        <EndedPanel
          sessionId={endedId}
          last={state.last!}
          onDismiss={() => dismiss(endedId)}
          onResume={(l) => void requestResume(l)}
          onChanged={lives.reload}
        />
      ) : (
        <StartForm disk={state.disk} resumable={resumable[0] ?? null} onResume={(l) => void requestResume(l)} onStarted={lives.reload} onDiscarded={dismiss} />
      )}
      <History
        lives={lives.data}
        error={lives.error}
        loading={lives.loading}
        reload={lives.reload}
        hideId={active ? state.sessionId ?? null : endedId}
        canResume={!active && !resumingLink}
        onResume={(l) => void requestResume(l)}
      />
      {resuming && (
        <SourcePickerDialog
          title="Continuar a gravação"
          intro={`Escolha onde a live de “${resuming.title}” está passando agora. A gravação segue na mesma sessão, com as partes e os momentos de antes.`}
          confirmLabel="Continuar gravação"
          preferName={resuming.source_label}
          onPick={(s) => resume(resuming, s)}
          onClose={() => setResuming(null)}
        />
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------- nova gravação
function StartForm({
  disk,
  resumable,
  onResume,
  onStarted,
  onDiscarded,
}: {
  disk?: RecordingDisk;
  resumable: LiveSession | null;
  onResume: (live: LiveSession) => void;
  onStarted: () => void;
  /** A gravação criada não chegou a começar e foi apagada: o painel "Live encerrada" não deve mostrá-la. */
  onDiscarded: (id: number) => void;
}) {
  const toast = useToast();
  const [projects, setProjects] = useState<Project[] | null>(null);
  const [projectsError, setProjectsError] = useState<string | null>(null);
  const [projectId, setProjectId] = useState("");
  const [title, setTitle] = useState(defaultTitle);
  const [sources, setSources] = useState<CaptureSource[] | null>(null);
  const [sourcesError, setSourcesError] = useState<string | null>(null);
  const [sourceId, setSourceId] = useState("");
  const [quality, setQuality] = useState<RecordingQuality>("1080p30");
  const [parts, setParts] = useState("600");
  const [rights, setRights] = useState(false);
  const [busy, setBusy] = useState(false);
  const [area, setArea] = useState<"full" | "crop">("full");
  const [crop, setCrop] = useState<CaptureCrop>(savedCrop);
  const [cropHistory, setCropHistory] = useState<CaptureCrop[]>([]);
  const [preview, setPreview] = useState<{ image: string; width: number; height: number } | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [channel, setChannel] = useState("");
  const [channelEdited, setChannelEdited] = useState(false);
  const [chatOn, setChatOn] = useState(true);
  const [diskFree, setDiskFree] = useState<number | null>(disk?.free ?? null);
  // "Link da live" é o padrão: roda escondido, sem som no PC
  const [mode, setModeState] = useState<SourceMode>(() => (readPref(MODE_KEY) === "screen" ? "screen" : "link"));
  const [linkText, setLinkText] = useState(() => readPref(LINK_KEY));
  const [linkTouched, setLinkTouched] = useState(false);
  const setMode = (m: SourceMode) => {
    setModeState(m);
    writePref(MODE_KEY, m);
  };
  const isLink = mode === "link";
  const parsedLink = useMemo(() => parseLiveLink(linkText), [linkText]);
  const link = "error" in parsedLink ? null : parsedLink;
  const linkError = "error" in parsedLink ? parsedLink.error : "";

  useEffect(() => {
    api.projects().then(
      (list) => {
        setProjects(list);
        setProjectId((cur) => cur || (list[0] ? String(list[0].id) : ""));
      },
      (e) => setProjectsError(errorMessage(e)),
    );
  }, []);

  // disco livre: o gravador informa quando sabe; senão pergunta ao motor (mesma pasta de dados)
  useEffect(() => {
    if (disk?.free != null) {
      setDiskFree(disk.free);
      return;
    }
    let alive = true;
    api.settings().then(
      (s) => alive && setDiskFree(s.storage?.disk_free_bytes ?? null),
      () => undefined,
    );
    return () => {
      alive = false;
    };
  }, [disk?.free]);

  const project = projects?.find((p) => String(p.id) === projectId) ?? null;
  // o canal do chat vem do link da Twitch (modo link) ou do streamer do projeto, enquanto a pessoa não digitar outro.
  // Live do YouTube ou da Kick: o chat da Twitch só é lido se a pessoa informar (a mesma live passando lá também).
  const autoChannel = isLink ? link?.twitch ?? "" : projectTwitch(project);
  useEffect(() => {
    if (!channelEdited) setChannel(autoChannel);
  }, [autoChannel, channelEdited]);
  // link novo da Twitch: o chat volta a seguir o canal do link
  const linkTwitch = isLink ? link?.twitch ?? "" : "";
  useEffect(() => {
    if (linkTwitch) setChannelEdited(false);
  }, [linkTwitch]);

  const loadSources = useCallback(async () => {
    if (!desktop) return;
    setSourcesError(null);
    try {
      const list = await desktop.listCaptureSources();
      setSources(list);
      setSourceId((cur) => (list.some((s) => s.id === cur) ? cur : list.find((s) => s.kind === "screen")?.id ?? list[0]?.id ?? ""));
    } catch (e) {
      setSourcesError(desktopError(e));
    }
  }, []);
  // a lista de telas e janelas só é pedida no modo tela
  useEffect(() => {
    if (!isLink && sources == null) void loadSources();
  }, [isLink, sources, loadSources]);

  const source = sources?.find((s) => s.id === sourceId) ?? null;

  const loadPreview = useCallback(async () => {
    if (!desktop || !sourceId) return;
    setPreviewError(null);
    try {
      setPreview(await desktop.capturePreview(sourceId));
    } catch (e) {
      setPreview(null);
      setPreviewError(desktopError(e));
    }
  }, [sourceId]);
  useEffect(() => {
    setPreview(null);
    if (area === "crop") void loadPreview();
  }, [area, loadPreview]);

  const q = QUALITY.find((o) => o.value === quality)!;
  const useCrop = !isLink && area === "crop";
  const perHour = gbPerHour(q.mbps, useCrop ? crop : null);
  const hoursFit = diskFree != null ? diskFree / (perHour * 1e9) : null;
  const login = twitchLogin(channel);
  const channelInvalid = channel.trim() !== "" && !login;
  const youtubeLink = isLink && link?.platform === "youtube";
  // campo vazio numa live do YouTube: o chat lido é o da própria live
  const youtubeChat = youtubeLink && channel.trim() === "";
  const hasSource = isLink ? !!link : !!source;
  const ready = !!projectId && hasSource && title.trim().length > 0 && rights && !(chatOn && channelInvalid);

  async function start() {
    if (!desktop) return;
    if (isLink ? !link : !source) return;
    setBusy(true);
    let created: LiveSession | null = null;
    try {
      const segmentSeconds = Number(parts);
      const chosen = useCrop ? crop : null;
      if (chosen) saveCrop(chosen);
      if (link) writePref(LINK_KEY, link.url);
      const label = isLink ? link!.label : source!.name;
      created = await api.createLive({
        project_id: Number(projectId),
        title: title.trim(),
        source_label: label,
        segment_seconds: segmentSeconds,
        capture: { crop: chosen, fps: quality === "1080p60" ? 60 : 30 },
        rights_confirmed: true,
        ...(isLink ? { source_kind: "link" as const, source_url: link!.url } : {}),
        chat_channel: login || undefined,
        // live do YouTube com o campo vazio: o motor lê o chat da própria live (precisa ir ligado)
        chat_enabled: chatOn && (!!login || youtubeChat),
      });
      await desktop.startRecording({
        sessionId: created.id,
        // o motor devolve o link já normalizado; é esse que o programa abre
        ...(isLink ? { sourceUrl: created.capture?.url || link!.url } : { sourceId: source!.id }),
        sourceName: isLink ? created.source_label || label : source!.name,
        title: title.trim(),
        segmentSeconds,
        overlapSeconds: created.overlap_seconds || overlapFor(segmentSeconds),
        quality,
        crop: chosen,
      });
      onStarted();
    } catch (e) {
      // a gravação criada no backend não chegou a começar: some da lista (nada foi gravado)
      if (created) {
        onDiscarded(created.id);
        await discardLive(created.id);
      }
      // "Cancelar" em "Preparando o gravador": o painel da gravação já avisou
      if (!(created && desktopError(e) === START_CANCELLED)) toast.error(created ? desktopError(e) : e);
      onStarted();
    } finally {
      setBusy(false);
    }
  }

  if (projectsError) return <LoadError message={projectsError} />;
  if (projects && projects.length === 0) {
    return (
      <Empty icon="folder" title="Crie um projeto antes de gravar" action={<ButtonLink to="/projetos" variant="primary">Ir para Projetos</ButtonLink>}>
        Os cortes da live entram num projeto, com o streamer, o glossário e a posição da câmera dele.
      </Empty>
    );
  }

  return (
    <Panel title="Nova gravação" className="rec-form">
      <div className="stack">
        {resumable && (
          <Notice
            tone="warn"
            title="Uma gravação parou antes da hora"
            action={
              <Button size="sm" variant="primary" icon="record" onClick={() => onResume(resumable)}>
                Continuar gravação
              </Button>
            }
          >
            “{resumable.title}” parou {resumable.ended_at ? `às ${fmtTime(resumable.ended_at)}` : "sem encerrar"}, com {fmtClock(resumable.elapsed)} gravados. Dá
            para continuar na mesma sessão até 12 h depois: as partes e os momentos de antes continuam valendo.
          </Notice>
        )}
        <div className="rec-fields">
          <Field label="Projeto" hint="O streamer, o glossário e a câmera dele vêm do projeto.">
            <Select value={projectId} onChange={setProjectId} options={(projects ?? []).map((p) => ({ value: String(p.id), label: p.name }))} disabled={!projects} />
          </Field>
          <Field label="Nome da gravação">
            <TextInput value={title} onChange={setTitle} maxLength={200} />
          </Field>
        </div>
        {project?.mode === "auto" && (
          <Notice tone="warn" title="Este projeto publica sozinho">
            Os cortes da live podem ir ao ar sem você revisar. Para aprovar um por um, mude o projeto para “Revisar antes”.
          </Notice>
        )}

        <div className="stack-sm">
          <span className="field-label" id="rec-mode-label">Como gravar</span>
          <div className="rec-modes" role="radiogroup" aria-labelledby="rec-mode-label">
            <ModeOption
              selected={isLink}
              onSelect={() => setMode("link")}
              icon="link"
              title="Link da live"
              badge="Recomendado"
              text="Roda em segundo plano, sem som no seu PC. Pode minimizar o Clipador."
            />
            <ModeOption
              selected={!isLink}
              onSelect={() => setMode("screen")}
              icon="frame"
              title="Tela ou janela"
              text="Grava o que aparece na tela e o som do computador. A live precisa ficar à vista."
            />
          </div>
        </div>

        {isLink ? (
          <div className="stack">
            <Field
              label="Link da live"
              hint={
                link ? (
                  <span className="rec-link-found">
                    <Badge tone="ok">{PLATFORM_NAME[link.platform]}</Badge>
                    <span>
                      {link.platform === "youtube"
                        ? link.id.startsWith("@") || link.id.startsWith("UC")
                          ? <>a live que estiver no ar no canal <span className="mono">{link.id}</span></>
                          : <>transmissão <span className="mono">{link.id}</span></>
                        : <>canal <span className="mono">{link.id}</span></>}
                    </span>
                  </span>
                ) : linkError && linkTouched ? (
                  <span className="text-danger">{linkError}</span>
                ) : (
                  "Cole o link da live da Twitch, do YouTube ou do Kick, como twitch.tv/gaules ou youtube.com/@canal/live."
                )
              }
            >
              <TextInput
                value={linkText}
                onChange={setLinkText}
                onBlur={() => setLinkTouched(true)}
                // link colado: o erro aparece na hora; digitando, só ao sair do campo
                onPaste={() => setLinkTouched(true)}
                placeholder="https://www.twitch.tv/nome-do-canal"
                maxLength={500}
                spellCheck={false}
                autoComplete="off"
                inputMode="url"
                aria-invalid={!!linkError && linkTouched}
              />
            </Field>
            <Notice tone="info" title="Pode minimizar e tirar o som do PC">
              O Clipador abre a live num player escondido dentro do programa, como um espectador, e grava só o som e a
              imagem dela: Discord, música e avisos do PC não entram. Basta o Clipador estar aberto (pode ser só na
              bandeja). Lives só para inscritos ou com restrição de idade não abrem, porque o player não entra na sua conta.
            </Notice>
          </div>
        ) : (
          <div className="stack">
            <div className="rec-sources-head">
              <span className="field-label">O que gravar</span>
              <Button size="sm" variant="ghost" icon="refresh" onClick={() => void loadSources()}>
                Atualizar lista
              </Button>
            </div>
            {sourcesError ? (
              <LoadError message={sourcesError} onRetry={() => void loadSources()} />
            ) : !sources ? (
              <Skeleton variant="cards" count={4} />
            ) : sources.length === 0 ? (
              <Empty compact title="Nenhuma tela ou janela encontrada.">Abra a live e clique em Atualizar lista.</Empty>
            ) : (
              <SourceGrid sources={sources} value={sourceId} onChange={setSourceId} />
            )}
            <Notice tone="info" title="Todo o som do computador entra na gravação">
              Discord, música, avisos e outros vídeos tocando no PC vão parar no áudio, na legenda e no título dos cortes.
              Feche ou silencie o que não for da live antes de começar.
            </Notice>

            {source && (
              <div className="stack">
                <div className="rec-sources-head">
                  <span className="field-label">O que vai para os cortes</span>
                  <Segmented
                    label="Área gravada"
                    value={area}
                    onChange={setArea}
                    options={[
                      { value: "full", label: source.kind === "screen" ? "Tela inteira" : "Janela inteira" },
                      { value: "crop", label: "Só a área da live" },
                    ]}
                  />
                </div>
                {area === "crop" &&
                  (previewError ? (
                    <LoadError message={previewError} onRetry={() => void loadPreview()} />
                  ) : !preview ? (
                    <Skeleton variant="cards" count={1} />
                  ) : (
                    <>
                      <AreaPicker
                        image={preview.image}
                        aspect={preview.width / Math.max(1, preview.height)}
                        crop={crop}
                        onChange={setCrop}
                        onCommit={(before) => setCropHistory((h) => [...h.slice(-9), before])}
                      />
                      <div className="rec-actions">
                        <span className="small muted">
                          Ajuste o retângulo em volta do player da live, sem abas, barra do navegador ou chat. Arraste fora dele para desenhar outro.
                        </span>
                        <span className="rec-actions-spacer" />
                        <Button
                          size="sm"
                          variant="ghost"
                          icon="undo"
                          disabled={cropHistory.length === 0}
                          onClick={() => {
                            const prev = cropHistory[cropHistory.length - 1];
                            if (!prev) return;
                            setCrop(prev);
                            setCropHistory((h) => h.slice(0, -1));
                          }}
                        >
                          Voltar à área anterior
                        </Button>
                        <Button size="sm" variant="ghost" icon="refresh" onClick={() => void loadPreview()}>
                          Atualizar imagem
                        </Button>
                      </div>
                    </>
                  ))}
              </div>
            )}
          </div>
        )}

        <div className="rec-fields">
          <Field
            label="Qualidade"
            hint={
              <>
                {isLink && "O player toca na maior qualidade que a live oferece (até 1080p). "}
                Até ~{fmtGb(perHour)} GB por hora; imagem parada ocupa bem menos.
                {diskFree != null && (
                  <>
                    {" "}
                    Livre no disco: {fmtBytes(diskFree)}, cabe ~{fmtHours(hoursFit)} nesta qualidade.
                  </>
                )}
              </>
            }
          >
            <Select value={quality} onChange={(v) => setQuality(v as RecordingQuality)} options={QUALITY} />
          </Field>
          <Field label="Tamanho das partes" hint="Cada parte vira cortes assim que termina. Partes menores dão cortes mais cedo.">
            <Select value={parts} onChange={setParts} options={PARTS} />
          </Field>
        </div>
        {hoursFit != null && hoursFit < 2 && (
          <Notice tone="warn" title="Pouco espaço no disco">
            Cabe só ~{fmtHours(hoursFit)} de gravação nesta qualidade. Libere espaço de gravações antigas ou escolha 720p.
          </Notice>
        )}

        <div className="rec-fields">
          <Field
            label="Canal da Twitch para ler o chat"
            hint={
              channelInvalid ? (
                <span className="text-danger">Use o nome do canal, como aparece em twitch.tv/nome.</span>
              ) : youtubeLink ? (
                youtubeChat ? (
                  "O chat desta live do YouTube é lido sozinho. Deixe este campo vazio."
                ) : (
                  "Com um canal aqui, o Clipador lê o chat da Twitch no lugar do chat do YouTube. Apague para ler o chat do YouTube."
                )
              ) : isLink && link && link.platform !== "twitch" ? (
                `O chat da ${PLATFORM_NAME[link.platform]} não é lido. Se a mesma live passa também na Twitch, informe o canal de lá; senão deixe vazio.`
              ) : (
                "Quando o chat explode (KKKK, CLIPA, ?????), o lance aparece como sugestão para você cortar. Só leitura, sem login."
              )
            }
          >
            <TextInput
              value={channel}
              onChange={(v) => {
                setChannel(v);
                setChannelEdited(true);
              }}
              placeholder={youtubeLink ? "vazio: lê o chat do YouTube" : "ex.: gaules"}
              maxLength={120}
              disabled={!chatOn}
              spellCheck={false}
            />
          </Field>
          <div className="rec-chat-switch">
            <Switch label="Ler o chat ao vivo" checked={chatOn} onChange={setChatOn} hint="Se desligar, a live é gravada sem ler o chat." />
          </div>
        </div>

        {!isLink && (
          <Notice tone="info" title="Antes de começar">
            O som gravado é o do computador inteiro: deixe tocando só a live. Uma janela pode ficar atrás de outras, mas
            não minimizada. A gravação continua com o Clipador fechado na bandeja. Para gravar sem depender da tela e
            do som do PC, use <strong>Link da live</strong>.
          </Notice>
        )}
        <Checkbox
          label="A live é minha ou tenho autorização do streamer para cortá-la e publicar os cortes."
          checked={rights}
          onChange={setRights}
        />
        <div className="rec-actions">
          <Button variant="primary" icon="record" busy={busy} disabled={!ready || busy} onClick={() => void start()}>
            Começar a gravar
          </Button>
          {isLink && !link ? (
            <span className="small muted">Cole o link da live para começar.</span>
          ) : (
            !rights && <span className="small muted">Confirme a autorização para começar.</span>
          )}
        </div>
      </div>
    </Panel>
  );
}

/** Uma das duas formas de gravar (cartão de escolha única). */
function ModeOption({
  selected,
  onSelect,
  icon,
  title,
  badge,
  text,
}: {
  selected: boolean;
  onSelect: () => void;
  icon: "link" | "frame";
  title: string;
  badge?: string;
  text: string;
}) {
  return (
    <button type="button" role="radio" aria-checked={selected} className={`rec-mode ${selected ? "is-selected" : ""}`} onClick={onSelect}>
      <span className="rec-mode-icon" aria-hidden="true">
        <Icon name={icon} size={18} />
      </span>
      <span className="rec-mode-body">
        <span className="rec-mode-title">
          {title}
          {badge && <Badge tone="ok">{badge}</Badge>}
        </span>
        <span className="rec-mode-text">{text}</span>
      </span>
    </button>
  );
}

/** Gravação criada no motor que não chegou a gravar nada: sai da lista. O motor só exclui gravações paradas. */
async function discardLive(id: number) {
  await api.stopLive(id, { status: "interrupted" }).catch(() => undefined);
  await api.deleteLive(id).catch(() => undefined);
}

// ---------------------------------------------------------------------------- gravação em andamento
const STATUS_LABEL: Record<RecordingState["status"], string> = {
  idle: "Parada",
  starting: "Iniciando…",
  recording: "Gravando",
  reconnecting: "Reconectando…",
  stopping: "Encerrando…",
};

function LivePanel({
  state,
  receivedAt,
  onStopped,
  onCancelled,
}: {
  state: RecordingState;
  receivedAt: number;
  onStopped: () => void;
  onCancelled: (id: number | null) => void;
}) {
  const toast = useToast();
  const confirm = useConfirm();
  const [marking, setMarking] = useState<MarkPreset | null>(null);
  const [labeling, setLabeling] = useState<string | null>(null);
  const [undoing, setUndoing] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [picking, setPicking] = useState(false);
  const sessionId = state.sessionId ?? null;
  const detail = usePolling(() => (sessionId ? api.live(sessionId) : Promise.resolve(null)), [sessionId], { active: () => true });
  const live = detail.data;
  const recording = state.status === "recording";
  const reconnecting = state.status === "reconnecting";
  const isLink = state.sourceKind === "link";
  // reconectando, o programa recusa a marca (não há captura para recortar): os botões ficam desligados (P9)
  const canMark = recording || reconnecting;
  const keys = shortcutsOf(state);
  const counted = live ? countedMarks(live).length : null;
  const pending = live ? pendingWork(live) : 0;

  // a reconexão automática deu certo enquanto o seletor estava aberto: ele fecha sozinho (P10)
  useEffect(() => {
    if (!reconnecting) setPicking(false);
  }, [reconnecting]);

  function markToast(r: MarkResult | { t: number; n: number | null }) {
    const res = r as Partial<MarkResult> & { t: number; n: number | null };
    if (res.state === "error") toast.error(res.message || "A marca não foi aceita.");
    else if (res.state === "pending") toast.info(`Marcado no PC em ${fmtClock(res.t)}, enviando…`);
    // o programa já diz o horário do momento anterior; `t` é o da tecla nova (P7)
    else if (res.merged) toast.ok(res.message || "Juntado ao momento anterior.");
    else
      toast.ok(
        `Momento${res.n != null ? ` nº ${res.n}` : ""} marcado em ${fmtClock(res.t)}. O recorte começa em ~30 s; o corte fica pronto em alguns minutos.`,
      );
  }

  async function mark(preset: MarkPreset) {
    if (!desktop) return;
    setMarking(preset);
    try {
      markToast(await desktop.markMoment({ preset }));
      void detail.reload();
    } catch (e) {
      toast.error(desktopError(e));
    } finally {
      setMarking(null);
    }
  }

  // marcar e rotular de uma vez: o mesmo momento do F8 (1 min antes), já com o rótulo, que chega ao Claude como dica
  async function markLabeled(label: string) {
    if (!desktop) return;
    setLabeling(label);
    try {
      const res = await desktop.markMoment({ preset: "mark", label });
      markToast(res);
      void detail.reload();
    } catch (e) {
      toast.error(desktopError(e));
    } finally {
      setLabeling(null);
    }
  }

  async function undo() {
    if (!desktop) return;
    setUndoing(true);
    try {
      await desktop.undoMark();
      toast.ok("Última marca desfeita.");
      void detail.reload();
    } catch (e) {
      toast.error(desktopError(e));
    } finally {
      setUndoing(false);
    }
  }

  async function stop() {
    if (!desktop) return;
    const ok = await confirm({
      title: "Parar a gravação?",
      message: "A última parte é fechada e cortada como as outras. Para gravar de novo, comece uma gravação nova.",
      confirmLabel: "Parar gravação",
      danger: true,
    });
    if (!ok) return;
    setStopping(true);
    try {
      await desktop.stopRecording();
      onStopped();
    } catch (e) {
      toast.error(desktopError(e));
    } finally {
      setStopping(false);
    }
  }

  async function cancelStart() {
    if (!desktop) return;
    setCancelling(true);
    // Só uma gravação nova, sem nada gravado, é apagada. Uma continuação (o programa diz `resumed`) ou uma
    // sessão de que o painel ainda não leu os dados volta a ficar interrompida: nada se perde (P1).
    const resumed = state.resumed !== false;
    try {
      await desktop.stopRecording().catch(() => undefined);
      let fresh = false;
      if (sessionId && !resumed) {
        const cur = await api.live(sessionId).catch(() => null); // sem resposta do motor: na dúvida, não apaga
        fresh = !!cur && cur.segments.length === 0 && cur.marks.length === 0;
      }
      if (sessionId && fresh) await discardLive(sessionId);
      else if (sessionId) await api.stopLive(sessionId, { status: "interrupted" }).catch(() => undefined);
      onCancelled(sessionId);
      toast.info("Gravação cancelada.");
      onStopped();
    } finally {
      setCancelling(false);
    }
  }

  async function switchSource(source: CaptureSource) {
    if (!desktop || !sessionId || !live) return;
    try {
      await desktop.resumeRecording({
        sessionId,
        sourceId: source.id,
        sourceName: source.name,
        title: state.title || live.title,
        segmentSeconds: live.segment_seconds,
        overlapSeconds: live.overlap_seconds || overlapFor(live.segment_seconds),
        quality: state.quality ?? qualityOf(live),
        crop: live.capture?.crop ?? null,
      });
      setPicking(false);
      toast.ok(`Gravando agora “${source.name}”.`);
    } catch (e) {
      toast.error(desktopError(e));
    }
  }

  const lastMark = state.lastMark;
  const chat = live?.chat;
  return (
    <Panel
      className="rec-live"
      title={
        <span className="rec-live-title">
          <span className={`rec-dot ${recording ? "is-on" : reconnecting ? "is-warn" : ""}`} aria-hidden="true" />
          {STATUS_LABEL[state.status]}
          <span className="rec-live-name">{state.title}</span>
        </span>
      }
    >
      <div className="stack">
        {state.status === "starting" && (
          <Notice
            tone="info"
            title="Preparando o gravador"
            action={
              <Button size="sm" busy={cancelling} disabled={cancelling} onClick={() => void cancelStart()}>
                Cancelar
              </Button>
            }
          >
            {isLink
              ? "Abrindo a live num player escondido. Pode levar alguns segundos (anúncio no começo, qualidade subindo para 1080p). Se demorar, confira se a live está no ar."
              : "Abrindo a captura da tela e do som. Se demorar, cancele e tente outra janela."}
          </Notice>
        )}
        {reconnecting && (
          <Notice
            tone="warn"
            title={isLink ? "O player da live parou; recarregando" : "A captura caiu; tentando de novo"}
            action={
              isLink ? undefined : (
                <Button size="sm" variant="primary" disabled={!live} onClick={() => setPicking(true)}>
                  Escolher outra janela
                </Button>
              )
            }
          >
            {state.reconnect?.reason || (isLink ? "O vídeo da live parou de tocar." : "A janela gravada sumiu ou o gravador parou.")}{" "}
            {state.reconnect && (
              <span className="mono">
                Tentativa {state.reconnect.attempt}
                {state.reconnect.nextInMs > 0 ? `, a próxima em ${Math.ceil(state.reconnect.nextInMs / 1000)} s` : ""}.
              </span>
            )}{" "}
            A sessão continua aberta: as partes e os momentos de antes não se perdem. Dá para marcar enquanto
            reconecta: o corte usa o que já foi gravado antes da queda.
          </Notice>
        )}
        {isLink && state.player && <PlayerLine player={state.player} />}
        <div className="rec-live-main">
          <div className="rec-clock mono" aria-label="Tempo gravado">
            <RecordingClock state={state} receivedAt={receivedAt} />
          </div>
          <dl className="rec-stats">
            <div><dt>Fonte</dt><dd title={state.sourceName}>{state.sourceName || "—"}</dd></div>
            <div><dt>{state.cropped ? "Área da live" : "Imagem"}</dt><dd className="mono" title={state.width ? `${state.width}×${state.height}, ${state.fps || "?"} quadros por segundo` : undefined}>{state.width ? `${state.height}p${state.fps || ""}` : "—"}</dd></div>
            <div>
              <dt>Som</dt>
              <dd title={isLink ? "Só o som da live, direto do player; nada sai nas caixas de som do PC" : undefined}>
                {state.audio == null ? "—" : !state.audio ? "sem som" : isLink ? "da live (mudo no PC)" : "do computador"}
              </dd>
            </div>
            <div><dt>Gravado</dt><dd className="mono">{fmtBytes(state.bytes ?? 0)}</dd></div>
            <div><dt>Partes</dt><dd className="mono">{state.segments ?? 0}</dd></div>
            <div>
              <dt>Momentos</dt>
              <dd className="mono" title="Contados pelo motor do Clipador">
                {counted ?? "—"}
                {state.pendingMarks ? <span className="text-warn"> +{state.pendingMarks} no PC</span> : null}
              </dd>
            </div>
          </dl>
        </div>
        {detail.error && (
          <Notice tone="warn" title="O motor do Clipador não respondeu">
            {detail.error} A gravação continua no PC; os momentos marcados ficam guardados e são enviados quando ele voltar.
          </Notice>
        )}
        {!!state.pendingMarks && !detail.error && (
          <Notice tone="info">
            {state.pendingMarks === 1 ? "1 momento guardado" : `${state.pendingMarks} momentos guardados`} no PC, esperando o motor aceitar.
          </Notice>
        )}

        <div className="rec-actions">
          {(Object.keys(MARK_PRESETS) as MarkPreset[]).map((p) => (
            <Button
              key={p}
              variant={p === "mark" ? "primary" : "default"}
              icon={p === "mark" ? "flag" : undefined}
              busy={marking === p}
              disabled={!canMark || marking != null || labeling != null}
              title={`${MARK_PRESETS[p].before} s antes e ${MARK_PRESETS[p].after} s depois${keys[p] ? ` (${keys[p]})` : ""}`}
              onClick={() => void mark(p)}
            >
              {MARK_PRESETS[p].button}
              {keys[p] && <Kbd>{keys[p]}</Kbd>}
            </Button>
          ))}
          <Button variant="ghost" icon="undo" busy={undoing} disabled={!canMark || undoing || !(state.canUndo ?? !!lastMark)} title={keys.undo ? `Desfazer a última marca (${keys.undo}), até 10 s depois` : "Desfazer a última marca, até 10 s depois"} onClick={() => void undo()}>
            Desfazer
          </Button>
          <span className="rec-actions-spacer" />
          <Button
            variant="danger"
            icon="stop"
            busy={stopping || state.status === "stopping"}
            disabled={!(recording || reconnecting) || stopping}
            onClick={() => void stop()}
          >
            Parar gravação
          </Button>
        </div>
        <QuickLabelButtons
          state={state}
          canMark={canMark}
          busyLabel={labeling}
          disabled={marking != null || labeling != null}
          onMark={(label) => void markLabeled(label)}
        />
        <ShortcutLine state={state} />
        {lastMark && <LastMarkLine mark={lastMark} />}

        <HealthBlock state={state} />

        {chat && chat.enabled && <ChatStatus chat={chat} />}
        {live && <ChatSuggestions live={live} onChanged={() => void detail.reload()} />}

        {live && (
          <div className="rec-detail">
            <section>
              <h3 className="rec-detail-title">Momentos marcados{counted ? ` (${counted})` : ""}</h3>
              <MarkList live={live} onChanged={() => void detail.reload()} emptyText="Nenhum ainda. Aperte F8 quando acontecer um lance bom." />
            </section>
            <section>
              <h3 className="rec-detail-title">Partes</h3>
              <SegmentList live={live} />
            </section>
          </div>
        )}
        {/* consulta rápida só enquanto há parte ou momento sendo cortado; senão a cada 15 s (P6) */}
        {sessionId != null && <LiveClips sessionId={sessionId} fast={pending > 0} />}
      </div>
      {picking && (
        <SourcePickerDialog
          title="Escolher outra janela"
          intro="A gravação continua na mesma sessão, com a mesma área da live. Escolha a janela onde a live está passando agora."
          confirmLabel="Gravar esta"
          preferName={state.sourceName}
          onPick={switchSource}
          onClose={() => setPicking(false)}
        />
      )}
    </Panel>
  );
}

/** As teclas que o Windows registrou de verdade; as que outro programa pegou aparecem como indisponíveis. */
function ShortcutLine({ state }: { state: RecordingState }) {
  const keys = shortcutsOf(state);
  const missing = (Object.keys(MARK_PRESETS) as MarkPreset[]).filter((p) => !keys[p]).map((p) => MARK_PRESETS[p].key);
  // F9/F10 só aparecem como "em uso" quando o programa já os conhece (versão antiga não manda o campo)
  const labeled = labelKeys(state);
  const known = state.shortcuts ?? {};
  for (const q of QUICK_LABELS) if (q.shortcut && q.shortcut in known && !labeled[q.shortcut]) missing.push(q.key!);
  if (!state.shortcuts && !keys.mark) {
    return <p className="small muted">A tecla F8 está em uso por outro programa; marque por aqui ou pela bandeja.</p>;
  }
  if (!state.shortcuts) {
    return (
      <p className="small muted">
        Ou aperte <Kbd>{keys.mark}</Kbd> em qualquer programa.
      </p>
    );
  }
  return (
    <p className="small muted">
      Em qualquer programa:{" "}
      {(Object.keys(MARK_PRESETS) as MarkPreset[])
        .filter((p) => keys[p])
        .map((p, i) => (
          <span key={p}>
            {i > 0 && " · "}
            <Kbd>{keys[p]}</Kbd> {MARK_PRESETS[p].label.toLowerCase()}
          </span>
        ))}
      {keys.undo && (
        <>
          {" · "}
          <Kbd>{keys.undo}</Kbd> desfaz
        </>
      )}
      {QUICK_LABELS.filter((q) => q.shortcut && labeled[q.shortcut]).map((q) => (
        <span key={q.text}>
          {" · "}
          <Kbd>{labeled[q.shortcut!]}</Kbd> marca “{q.text}”
        </span>
      ))}
      {missing.length > 0 && <span className="text-warn"> · {missing.join(", ")} em uso por outro programa</span>}
    </p>
  );
}

function LastMarkLine({ mark }: { mark: NonNullable<RecordingState["lastMark"]> }) {
  const text =
    mark.state === "error"
      ? mark.message || "A última marca não foi aceita."
      : mark.undone
        ? `${mark.message || (mark.n != null ? `Momento nº ${mark.n} desfeito` : "Marca desfeita")}.`
        : mark.state === "pending"
          ? `Último momento (${fmtClock(mark.t)}) guardado no PC, enviando…`
          : mark.merged
            ? // o programa diz o horário do momento anterior; `t` é o da tecla nova (P7)
              `Último momento: ${mark.message ? mark.message.charAt(0).toLowerCase() + mark.message.slice(1).replace(/\.$/, "") : "juntado ao anterior"}.`
            : `Último momento${mark.n != null ? `: nº ${mark.n}` : ""} em ${fmtClock(mark.t)}${mark.label ? ` (${mark.label})` : ""}.`;
  return (
    <p className={`small ${mark.state === "error" ? "text-danger" : mark.state === "pending" ? "text-warn" : "muted"}`} role="status">
      {text}
    </p>
  );
}

const PLAYER_STATUS: Record<RecordingPlayer["state"], { label: string; tone: "info" | "ok" | "warn" | "danger" | "neutral" }> = {
  loading: { label: "abrindo a live", tone: "info" },
  playing: { label: "tocando ao vivo", tone: "ok" },
  ad: { label: "anúncio", tone: "warn" },
  buffering: { label: "carregando o vídeo", tone: "info" },
  paused: { label: "pausado", tone: "warn" },
  offline: { label: "live fora do ar", tone: "danger" },
  error: { label: "com problema", tone: "danger" },
};

/** Estado do player escondido (modo link): o que ele está tocando agora e o que acontece em seguida. */
function PlayerLine({ player }: { player: RecordingPlayer }) {
  const st = PLAYER_STATUS[player.state] ?? { label: player.state, tone: "neutral" as const };
  const platform = PLATFORM_OF[player.platform] ?? "";
  const size = player.width && player.height ? `${player.width}×${player.height}` : "";
  const line = (
    <div className="rec-chat" role="status">
      <span className="small">Player{platform ? ` ${platform}` : ""}</span>
      <Badge tone={st.tone}>{st.label}</Badge>
      {size && player.state === "playing" && <span className="small muted mono">{size}</span>}
      {player.message && player.state !== "offline" && player.state !== "error" && <span className="small muted">{player.message}</span>}
    </div>
  );
  if (player.state === "offline") {
    return (
      <>
        {line}
        <Notice tone="warn" title="A live parece ter acabado">
          {player.message ? `${player.message} ` : ""}Se ela não voltar em 3 minutos, a gravação termina sozinha. Tudo o que
          foi gravado continua sendo cortado.
        </Notice>
      </>
    );
  }
  if (player.state === "error") {
    return (
      <>
        {line}
        <Notice tone="danger" title="O player não consegue tocar a live">
          {player.message || "A plataforma recusou o vídeo."} O Clipador continua tentando; se a live for só para inscritos ou
          tiver restrição de idade, ela não abre no player.
        </Notice>
      </>
    );
  }
  if (player.state === "ad") {
    return (
      <>
        {line}
        <p className="small muted">
          Passando anúncio no player; a live volta sozinha em seguida. Se um corte pegar este trecho, é só rejeitar.
        </p>
      </>
    );
  }
  return line;
}

const CHAT_STATUS: Record<string, { label: string; tone: "info" | "ok" | "warn" | "danger" | "neutral" }> = {
  off: { label: "desligado", tone: "neutral" },
  connecting: { label: "conectando", tone: "info" },
  live: { label: "lendo ao vivo", tone: "ok" },
  error: { label: "com problema", tone: "danger" },
};

function ChatStatus({ chat }: { chat: NonNullable<LiveSession["chat"]> }) {
  const st = CHAT_STATUS[chat.status] ?? { label: chat.status, tone: "neutral" as const };
  const messages = chatCount(chat.messages);
  const suggestions = chatCount(chat.suggestions);
  return (
    <div className="rec-chat">
      <span className="small">
        {chat.platform === "youtube" ? (
          <>Chat do YouTube</>
        ) : (
          <>
            Chat de <span className="mono">twitch.tv/{chat.channel}</span>
          </>
        )}
      </span>
      <Badge tone={st.tone}>{st.label}</Badge>
      <span className="small muted">
        {messages.toLocaleString("pt-BR")} {messages === 1 ? "mensagem" : "mensagens"} · {suggestions} {suggestions === 1 ? "sugestão" : "sugestões"}
      </span>
      {chat.status === "error" && chat.error && <span className="small text-danger">{chat.error}</span>}
    </div>
  );
}

// ---------------------------------------------------------------------------- live encerrada
function EndedPanel({
  sessionId,
  last,
  onDismiss,
  onResume,
  onChanged,
}: {
  sessionId: number;
  last: NonNullable<RecordingState["last"]>;
  onDismiss: () => void;
  onResume: (live: LiveSession) => void;
  onChanged: () => void;
}) {
  const freeSpace = useFreeSpace();
  const detail = usePolling(() => api.live(sessionId), [sessionId], { active: (l) => pendingWork(l) > 0 || l.status === "recording" });
  const live = detail.data;

  // a gravação foi excluída (ou nunca chegou a existir): volta ao formulário
  const [gone, setGone] = useState(false);
  useEffect(() => {
    if (detail.error && !live) {
      api.live(sessionId).catch((e) => {
        if (e instanceof ApiError && e.status === 404) setGone(true);
      });
    }
  }, [detail.error, live, sessionId]);
  useEffect(() => {
    if (gone) onDismiss();
  }, [gone, onDismiss]);

  if (detail.error && !live) return <LoadError message={detail.error} onRetry={() => void detail.reload()} />;
  if (!live) return <Skeleton variant="rows" count={3} />;

  const pending = pendingWork(live);
  const parts = partsProgress(live);
  const interrupted = live.status === "interrupted" || live.status === "orphan" || last.status === "interrupted";
  const reload = () => {
    void detail.reload();
    onChanged();
  };
  return (
    <Panel
      className="rec-live rec-ended"
      title={
        <span className="rec-live-title">
          <span className="rec-dot" aria-hidden="true" />
          {interrupted ? "Gravação interrompida" : "Live encerrada"}
          <span className="rec-live-name">{live.title}</span>
        </span>
      }
      actions={
        <Button variant="primary" icon="record" onClick={onDismiss}>
          Nova gravação
        </Button>
      }
    >
      <div className="stack">
        {interrupted && (
          <Notice
            tone="warn"
            title="A gravação parou antes da hora"
            action={
              isResumable(live) ? (
                <Button size="sm" variant="primary" icon="record" onClick={() => onResume(live)}>
                  Continuar gravação
                </Button>
              ) : undefined
            }
          >
            {last.message || "O gravador parou."} O que foi gravado ({fmtClock(live.elapsed)}) continua sendo cortado.
          </Notice>
        )}
        <dl className="rec-stats rec-ended-stats">
          <div><dt>Duração</dt><dd className="mono">{fmtClock(live.elapsed)}</dd></div>
          <div>
            <dt>Partes cortadas</dt>
            <dd className="mono">
              {parts.done}/{parts.total}
            </dd>
          </div>
          <div><dt>Momentos</dt><dd className="mono">{countedMarks(live).length}</dd></div>
          <div>
            <dt>Cortes prontos</dt>
            <dd className="mono">
              {live.clips_ready}/{live.clips}
            </dd>
          </div>
          <div><dt>Gravação bruta</dt><dd className="mono">{live.has_files ? fmtBytes(live.raw_bytes ?? null) : "apagada"}</dd></div>
        </dl>
        {pending > 0 ? (
          <Notice tone="info" title={`Ainda cortando ${pending} ${pending === 1 ? "parte ou momento" : "partes e momentos"}`}>
            Os cortes aparecem abaixo assim que ficam prontos. Liberar espaço fica disponível quando tudo terminar.
          </Notice>
        ) : (
          live.has_files && (
            <div className="rec-actions">
              <span className="small muted">
                Tudo cortado. A gravação bruta não é mais necessária para os cortes
                {chatSuggestions(live).length > 0 ? "; as sugestões do chat continuam cortáveis pelas partes." : "."}
              </span>
              <span className="rec-actions-spacer" />
              <Button size="sm" variant="ghost" icon="trash" onClick={() => void freeSpace(live, reload)}>
                Liberar espaço{live.raw_bytes ? ` (${fmtBytes(live.raw_bytes)})` : ""}
              </Button>
            </div>
          )
        )}
        <ChatSuggestions live={live} onChanged={reload} />
        <SessionDetail live={live} onChanged={reload} />
        <LiveClips sessionId={live.id} fast={pending > 0} />
      </div>
    </Panel>
  );
}

/** Confirmação de "Liberar espaço" com quanto sai do disco e o que continua. */
function useFreeSpace() {
  const toast = useToast();
  const confirm = useConfirm();
  return useCallback(
    async (live: LiveSession, after: () => void) => {
      const size = live.raw_bytes ? fmtBytes(live.raw_bytes) : null;
      const waiting = chatSuggestions(live).length;
      const ok = await confirm({
        title: size ? `Liberar ${size}?` : "Apagar a gravação bruta?",
        message: (
          <>
            Apaga do disco os arquivos brutos da gravação “{live.title}”{size ? ` (${size})` : ""}. Os vídeos das partes e dos
            momentos continuam na biblioteca com os cortes, e dá para editar e renderizar de novo. Só não dá mais para
            recortar um trecho novo direto da gravação bruta.
            {waiting > 0 &&
              ` ${waiting === 1 ? "A sugestão do chat ainda pendente continua" : `As ${waiting} sugestões do chat ainda pendentes continuam`} cortável pelas partes já prontas.`}
          </>
        ),
        confirmLabel: size ? `Liberar ${size}` : "Apagar gravação bruta",
        danger: true,
      });
      if (!ok) return;
      try {
        await api.deleteLiveFiles(live.id);
        toast.ok(size ? `${size} liberados.` : "Gravação bruta apagada.");
        after();
      } catch (e) {
        toast.error(e);
      }
    },
    [confirm, toast],
  );
}

// ---------------------------------------------------------------------------- gravações anteriores
const LIVE_STATUS: Record<LiveSession["status"], { label: string; tone: "info" | "neutral" | "warn" }> = {
  recording: { label: "gravando", tone: "info" },
  orphan: { label: "sem sinal do programa", tone: "warn" },
  stopped: { label: "encerrada", tone: "neutral" },
  interrupted: { label: "interrompida", tone: "warn" },
};

function History({
  lives,
  error,
  loading,
  reload,
  hideId,
  canResume,
  onResume,
}: {
  lives: LiveSession[] | null;
  error: string | null;
  loading: boolean;
  reload: () => Promise<void> | void;
  hideId: number | null;
  canResume: boolean;
  onResume: (live: LiveSession) => void;
}) {
  const toast = useToast();
  const confirm = useConfirm();
  const freeSpace = useFreeSpace();
  const [open, setOpen] = useState<number | null>(null);
  const [detail, setDetail] = useState<LiveSession | null>(null);
  const [tick, setTick] = useState(0);
  const shown = useMemo(() => (lives ?? []).filter((l) => l.id !== hideId), [lives, hideId]);

  useEffect(() => {
    if (open == null) return setDetail(null);
    let alive = true;
    api.live(open).then((d) => alive && setDetail(d), () => alive && setDetail(null));
    return () => {
      alive = false;
    };
  }, [open, lives, tick]);

  async function remove(live: LiveSession) {
    const ok = await confirm({
      title: "Excluir esta gravação?",
      message: "Some da lista e a gravação bruta sai do disco. Os vídeos e cortes criados a partir dela continuam na biblioteca.",
      confirmLabel: "Excluir",
      danger: true,
    });
    if (!ok) return;
    try {
      await api.deleteLive(live.id);
      if (open === live.id) setOpen(null);
      void reload();
    } catch (e) {
      toast.error(e);
    }
  }

  if (error && !lives) return <LoadError message={error} onRetry={() => void reload()} />;
  if (loading && !lives) return <Skeleton variant="rows" count={3} />;
  if (shown.length === 0) return null;
  return (
    <Panel title="Gravações anteriores" flush>
      <ul className="rec-history">
        {shown.map((l) => {
          const st = LIVE_STATUS[l.status] ?? { label: l.status, tone: "neutral" as const };
          const parts = l.segments.filter((s) => s.state !== "discarded").length;
          const moments = countedMarks(l).length;
          const busy = pendingWork(l);
          const waiting = chatSuggestions(l).length;
          return (
            <li key={l.id} className="rec-history-item">
              <div className="rec-history-row">
                <button type="button" className="rec-history-open" aria-expanded={open === l.id} onClick={() => setOpen(open === l.id ? null : l.id)}>
                  <span className="rec-history-name">{l.title}</span>
                  <span className="small muted">
                    {fmtDateTime(l.started_at)} · {isLinkLive(l) && l.source_label ? `${l.source_label} · ` : ""}{fmtClock(l.elapsed)} · {parts} {parts === 1 ? "parte" : "partes"} · {moments}{" "}
                    {moments === 1 ? "momento" : "momentos"} · {l.clips_ready}/{l.clips} cortes prontos
                    {busy > 0 ? ` · cortando ${busy}` : ""}
                    {waiting > 0 ? ` · ${waiting} ${waiting === 1 ? "sugestão do chat pendente" : "sugestões do chat pendentes"}` : ""}
                  </span>
                </button>
                <Badge tone={st.tone}>{st.label}</Badge>
                {canResume && isResumable(l) && (
                  <Button size="sm" variant="primary" className="is-soft" icon="record" onClick={() => onResume(l)}>
                    Continuar
                  </Button>
                )}
                {l.has_files && l.status !== "recording" && (
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busy > 0}
                    onClick={() => void freeSpace(l, () => void reload())}
                    title={busy > 0 ? "Espere terminar de cortar: as partes ainda usam a gravação bruta" : "Apaga a gravação bruta do disco"}
                  >
                    Liberar espaço{l.raw_bytes ? ` (${fmtBytes(l.raw_bytes)})` : ""}
                  </Button>
                )}
                <Button size="sm" variant="ghost" icon="trash" onClick={() => void remove(l)} aria-label={`Excluir ${l.title}`} />
              </div>
              {open === l.id && detail && detail.id === l.id && (
                <div className="stack">
                  <ChatSuggestions live={detail} onChanged={() => setTick((t) => t + 1)} />
                  <SessionDetail live={detail} onChanged={() => setTick((t) => t + 1)} />
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </Panel>
  );
}
