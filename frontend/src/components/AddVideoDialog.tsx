import { useCallback, useEffect, useRef, useState, type DragEvent } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage, type Project, type Video } from "../api";
import { desktop, desktopError, droppedPaths, isDesktop, onDroppedPaths, takePendingDrop } from "../desktop";
import { fmtBytes } from "../format";
import { Dialog } from "./Dialog";
import { useToast } from "./Feedback";
import { Icon } from "./Icon";
import { Badge, Button, Checkbox, Field, IconButton, Notice, Select, Tabs, TextInput } from "./ui";
import { useUploads } from "./Uploads";

const EXTENSIONS = [".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v", ".flv", ".ts"];
const FORMATS = "MP4, MOV, MKV, WEBM, AVI, M4V, FLV ou TS";
const hasVideoExt = (name: string) => EXTENSIONS.some((ext) => name.toLowerCase().endsWith(ext));
const baseName = (path: string) => path.split(/[\\/]/).pop() || path;
type Mode = "upload" | "url" | "local";

/** Desktop: arquivo escolhido no computador, importado pelo caminho (sem cópia nem envio). */
interface LocalItem {
  path: string;
  state: "pending" | "importing" | "done" | "error";
  error?: string;
  video?: Video;
}

interface Props {
  projects: Project[];
  defaultProjectId: number | null;
  onClose: () => void;
  /** Chamado quando um vídeo é criado por link ou caminho local (uploads avisam pela fila). */
  onImported: (video: Video) => void;
}

export function AddVideoDialog({ projects, defaultProjectId, onClose, onImported }: Props) {
  const uploads = useUploads();
  const toast = useToast();
  const [mode, setMode] = useState<Mode>("upload");
  const [projectId, setProjectId] = useState<number | null>(defaultProjectId ?? projects[0]?.id ?? null);
  const [game, setGame] = useState("");
  const [title, setTitle] = useState("");
  const [rights, setRights] = useState(false);
  const [files, setFiles] = useState<File[]>([]);
  const [locals, setLocals] = useState<LocalItem[]>([]);
  const [rejected, setRejected] = useState<string[]>([]);
  const [url, setUrl] = useState("");
  const [localPath, setLocalPath] = useState("");
  const [dragging, setDragging] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [maxGb, setMaxGb] = useState<number | null>(null);
  const [chatFile, setChatFile] = useState<File | null>(null);
  const fileInput = useRef<HTMLInputElement>(null);

  useEffect(() => {
    api.settings().then(
      (s) => setMaxGb(s.limits.max_upload_gb),
      () => undefined,
    );
  }, []);

  const project = projects.find((p) => p.id === projectId) ?? null;
  const addFiles = (list: FileList | File[]) => {
    const incoming = Array.from(list);
    const good = incoming.filter((f) => hasVideoExt(f.name));
    setRejected(incoming.filter((f) => !hasVideoExt(f.name)).map((f) => f.name));
    setFiles((current) => [...current, ...good.filter((f) => !current.some((c) => c.name === f.name && c.size === f.size))]);
  };
  const addPaths = useCallback((paths: string[]) => {
    if (paths.length === 0) return;
    const good = paths.filter(hasVideoExt);
    setRejected(paths.filter((p) => !hasVideoExt(p)).map(baseName));
    setLocals((current) => [...current, ...good.filter((p) => !current.some((c) => c.path === p)).map<LocalItem>((path) => ({ path, state: "pending" }))]);
    setMode("upload");
    setError(null);
  }, []);

  // Desktop: vídeos soltos em qualquer ponto da janela entram nesta lista (inclusive os que abriram o diálogo).
  useEffect(() => {
    if (!isDesktop) return;
    addPaths(takePendingDrop());
    return onDroppedPaths(addPaths);
  }, [addPaths]);

  const onDrop = (e: DragEvent) => {
    e.preventDefault();
    setDragging(false);
    if (isDesktop) addPaths(droppedPaths(e.dataTransfer.files));
    else if (e.dataTransfer.files.length) addFiles(e.dataTransfer.files);
  };
  const pick = async () => {
    if (!desktop) return fileInput.current?.click();
    try {
      addPaths(await desktop.pickVideoFiles());
    } catch (e) {
      setError(desktopError(e));
    }
  };

  const tooBig = maxGb != null ? files.filter((f) => f.size > maxGb * 1024 ** 3) : [];
  const localTodo = locals.filter((it) => it.state !== "done");
  const localDone = locals.filter((it) => it.state === "done");
  const uploadReady = isDesktop ? localTodo.length > 0 : files.length > 0 && tooBig.length === 0;
  const ready = projectId != null && rights && (mode === "upload" ? uploadReady : mode === "url" ? url.trim() !== "" : localPath.trim() !== "");

  /** Chat exportado da live, anexado logo depois de o vídeo entrar (só quando entra um vídeo por vez). */
  const chatAllowed = mode !== "upload" || (isDesktop && localTodo.length === 1);
  const attachChat = async (video: Video) => {
    if (!chatFile || !chatAllowed) return;
    try {
      await api.uploadChat(video.id, chatFile);
    } catch (e) {
      toast.error(`O vídeo entrou, mas o chat não foi anexado: ${errorMessage(e)} Anexe de novo na página do vídeo.`);
    }
  };

  /** Desktop: um POST /api/videos/import por arquivo, com o resultado mostrado em cada linha. */
  const importLocals = async (project_id: number) => {
    const queue = localTodo.map((it) => it.path);
    const update = (path: string, changes: Partial<LocalItem>) => setLocals((list) => list.map((it) => (it.path === path ? { ...it, ...changes } : it)));
    setBusy(true);
    let failed = 0;
    let last: Video | undefined;
    for (const path of queue) {
      update(path, { state: "importing", error: undefined });
      try {
        last = await api.importVideo({ project_id, local_path: path, game: game.trim() || undefined, rights_confirmed: rights });
        if (queue.length === 1) await attachChat(last);
        update(path, { state: "done", video: last });
      } catch (e) {
        failed++;
        update(path, { state: "error", error: errorMessage(e) });
      }
    }
    setBusy(false);
    const added = localDone.length + queue.length - failed;
    if (failed > 0) {
      setError(failed === 1 ? "Um arquivo não foi adicionado. O motivo aparece na lista abaixo." : `${failed} arquivos não foram adicionados. O motivo aparece em cada um, na lista abaixo.`);
    } else if (last) {
      toast.ok(added === 1 ? "Vídeo adicionado. O processamento já começou." : `${added} vídeos adicionados. O processamento já começou.`);
      onImported(last);
    }
  };

  const submit = async () => {
    if (projectId == null) return;
    setError(null);
    if (mode === "upload") {
      if (isDesktop) return importLocals(projectId);
      uploads.add(files, { projectId, game: game.trim() });
      toast.info(files.length === 1 ? "Envio iniciado. Você pode continuar usando o painel." : `${files.length} arquivos na fila de envio, um por vez.`);
      onClose();
      return;
    }
    setBusy(true);
    try {
      const video = await api.importVideo({
        project_id: projectId,
        url: mode === "url" ? url.trim() : undefined,
        local_path: mode === "local" ? localPath.trim() : undefined,
        title: title.trim() || undefined,
        game: game.trim() || undefined,
        rights_confirmed: rights,
      });
      await attachChat(video);
      toast.ok(mode === "url" ? "Importação iniciada. O download aparece nas tarefas." : "Vídeo adicionado. O processamento já começou.");
      onImported(video);
    } catch (e) {
      setError(errorMessage(e));
      setBusy(false);
    }
  };
  // se parte dos arquivos já entrou, fechar também atualiza a biblioteca
  const close = () => {
    const done = localDone[0]?.video;
    if (done) onImported(done);
    else onClose();
  };

  if (projects.length === 0) {
    return (
      <Dialog title="Adicionar vídeo" onClose={onClose} size="sm" footer={<Button onClick={onClose}>Fechar</Button>}>
        <Notice tone="info" title="Crie um projeto primeiro">
          Todo vídeo pertence a um projeto, que guarda o jogo, o tom e as preferências de corte. <Link to="/projetos">Criar projeto</Link>
        </Notice>
      </Dialog>
    );
  }

  const submitLabel =
    mode !== "upload"
      ? "Importar"
      : isDesktop
        ? localTodo.some((it) => it.state === "error")
          ? "Tentar de novo"
          : localTodo.length > 1
            ? `Adicionar ${localTodo.length} vídeos`
            : "Adicionar vídeo"
        : files.length > 1
          ? `Enviar ${files.length} arquivos`
          : "Enviar";

  return (
    <Dialog
      title="Adicionar vídeo"
      onClose={close}
      locked={busy}
      footer={
        <>
          <Button onClick={close} disabled={busy}>
            {localDone.length > 0 ? "Concluir" : "Voltar"}
          </Button>
          <Button variant="primary" busy={busy} disabled={!ready} onClick={submit}>
            {submitLabel}
          </Button>
        </>
      }
    >
      <div className="stack">
        <Tabs
          label="Origem do vídeo"
          value={mode}
          onChange={(m) => {
            setMode(m);
            setError(null);
          }}
          tabs={[
            isDesktop ? { id: "upload", label: "Escolher arquivos", icon: "film" } : { id: "upload", label: "Enviar arquivo", icon: "upload" },
            { id: "url", label: "Link direto", icon: "link" },
            { id: "local", label: "Caminho local", icon: "folder" },
          ]}
        />
        {error && <Notice tone="danger">{error}</Notice>}

        {mode === "upload" && (
          <div className="stack-sm">
            <div
              className={`dropzone ${dragging ? "is-over" : ""}`}
              onDragOver={(e) => {
                e.preventDefault();
                setDragging(true);
              }}
              onDragLeave={() => setDragging(false)}
              onDrop={onDrop}
            >
              <Icon name={isDesktop ? "film" : "upload"} size={24} className="dropzone-icon" />
              <p className="dropzone-title">Arraste os vídeos para cá</p>
              <Button size="sm" onClick={pick} disabled={busy}>
                Escolher arquivos
              </Button>
              {isDesktop ? (
                <p className="small muted">
                  {FORMATS}. O vídeo é usado onde está, sem cópia: não mova nem apague o original enquanto ele estiver na biblioteca.
                </p>
              ) : (
                <>
                  <input
                    ref={fileInput}
                    type="file"
                    multiple
                    accept={EXTENSIONS.join(",") + ",video/*"}
                    className="sr-only"
                    aria-label="Arquivos de vídeo"
                    tabIndex={-1}
                    onChange={(e) => {
                      if (e.target.files) addFiles(e.target.files);
                      e.target.value = "";
                    }}
                  />
                  <p className="small muted">
                    {FORMATS}
                    {maxGb != null ? `, até ${maxGb.toLocaleString("pt-BR")} GB por arquivo` : ""}. Vários arquivos são enviados um por vez.
                  </p>
                </>
              )}
            </div>
            {rejected.length > 0 && <Notice tone="warn">Formato não suportado, ignorado: {rejected.join(", ")}</Notice>}
            {tooBig.length > 0 && <Notice tone="danger">Acima do limite de envio: {tooBig.map((f) => f.name).join(", ")}</Notice>}
            {!isDesktop && files.length > 0 && (
              <ul className="list file-list">
                {files.map((f) => (
                  <li key={f.name + f.size} className="row-between">
                    <span className="break">{f.name}</span>
                    <span className="row">
                      <span className="mono muted">{fmtBytes(f.size)}</span>
                      <IconButton icon="x" label={`Remover ${f.name}`} onClick={() => setFiles((list) => list.filter((x) => x !== f))} />
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {isDesktop && locals.length > 0 && (
              <ul className="list file-list" aria-label="Arquivos escolhidos">
                {locals.map((it) => (
                  <li key={it.path} className="local-file">
                    <span className="local-file-text">
                      <span className="break strong">{baseName(it.path)}</span>
                      <span className="small muted break mono local-file-path">{it.path}</span>
                      {it.error && <span className="small text-danger break">{it.error}</span>}
                    </span>
                    <span className="row">
                      {it.state === "importing" && <span className="spinner" role="status" aria-label="Adicionando" />}
                      {it.state === "done" && <Badge tone="ok">Adicionado</Badge>}
                      {it.state === "error" && <Badge tone="danger">Não adicionado</Badge>}
                      {(it.state === "pending" || it.state === "error") && (
                        <IconButton icon="x" label={`Remover ${baseName(it.path)}`} disabled={busy} onClick={() => setLocals((list) => list.filter((x) => x.path !== it.path))} />
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
        {mode === "url" && (
          <Field
            label="Link do arquivo de vídeo"
            hint="Use um link direto para o arquivo (por exemplo, do seu próprio armazenamento). Links de páginas do YouTube, Twitch, TikTok ou Instagram não são importados: baixe o original pelo painel oficial da plataforma e envie o arquivo."
          >
            <TextInput type="url" value={url} onChange={setUrl} placeholder="https://" />
          </Field>
        )}
        {mode === "local" && (
          <Field label="Caminho do arquivo neste computador" hint="O arquivo continua onde está; o Clipador lê o vídeo a partir desse caminho e nunca o apaga.">
            <TextInput value={localPath} onChange={setLocalPath} placeholder="D:\Gravações\partida.mp4" spellCheck={false} />
          </Field>
        )}

        <div className="grid-2 add-video-details">
          <Field label="Projeto">
            <Select value={String(projectId ?? "")} onChange={(v) => setProjectId(Number(v))} options={projects.map((p) => ({ value: String(p.id), label: p.name }))} disabled={busy} />
          </Field>
          <Field label="Jogo (opcional)" hint={project?.game ? `Em branco, vale o jogo do projeto: ${project.game}.` : "Em branco, o Clipador tenta identificar e pede sua confirmação."}>
            <TextInput value={game} onChange={setGame} maxLength={160} disabled={busy} />
          </Field>
          {mode !== "upload" && (
            <Field label="Título (opcional)" className="span-2" hint="Em branco, usa o nome do arquivo.">
              <TextInput value={title} onChange={setTitle} maxLength={300} />
            </Field>
          )}
        </div>
        {chatAllowed && (
          <label className="field">
            <span className="field-label">Chat da live (opcional)</span>
            <input className="file-input" type="file" accept=".json,.jsonl,.txt,.log" disabled={busy} onChange={(e) => setChatFile(e.target.files?.[0] ?? null)} />
            <span className="field-hint">Arquivo exportado pelo TwitchDownloader, pelo chat-downloader ou o live_chat.json do yt-dlp. Os picos do chat entram na escolha dos cortes.</span>
          </label>
        )}
        <Checkbox label="Este vídeo é meu ou tenho autorização para usá-lo" checked={rights} onChange={setRights} disabled={busy} hint="Obrigatório para adicionar qualquer vídeo." />
      </div>
    </Dialog>
  );
}
