import { useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, media, type Video } from "../api";
import { AddVideoDialog } from "../components/AddVideoDialog";
import { ClipCard } from "../components/ClipCard";
import { Icon } from "../components/Icon";
import { VideoStatusBadge } from "../components/status";
import { OpenReadyFolder } from "../components/OpenReadyFolder";
import { Badge, Button, Empty, LoadError, PageHeader, Panel, Progress, Select, Skeleton, Tabs, Thumb } from "../components/ui";
import { useUploads, type UploadItem } from "../components/Uploads";
import { isDesktop } from "../desktop";
import { APPROVAL, CLIP_STATUS, fmtBytes, fmtClock, fmtPercent, fmtRelative } from "../format";
import { usePolling } from "../hooks/usePolling";

function stageLabel(video: Video) {
  return video.stages.find((s) => s.key === video.stage)?.label ?? "";
}

/** Busca sem diferença de maiúsculas nem de acentos ("transmissao" encontra "Transmissão"). */
const fold = (text: string) => text.normalize("NFD").replace(/[̀-ͯ]/g, "").toLowerCase();

function VideoCard({ video, projectName, pendingReview }: { video: Video; projectName?: string; pendingReview: number }) {
  const processing = video.status === "processing" || video.status === "queued";
  const clipCount = video.clip_count ?? 0;
  return (
    <article className="card has-media video-card">
      <Link to={`/videos/${video.id}`} className="card-media video-media" aria-label={`Abrir ${video.title}`}>
        {/* a miniatura só existe depois da validação: o parâmetro muda para o navegador tentar de novo */}
        <Thumb src={`${media.videoPoster(video.id)}?s=${video.stage === "ingest" || video.stage === "" ? 0 : 1}`} alt="" />
        {video.status !== "ready" && (
          <span className="media-status">
            <VideoStatusBadge video={video} />
          </span>
        )}
        {video.duration > 0 && <span className="media-tag media-br">{fmtClock(video.duration)}</span>}
        {processing && (
          <span className="media-progress">
            <Progress value={video.progress} label={`Processamento de ${video.title}`} />
          </span>
        )}
      </Link>
      <div className="card-body">
        <Link to={`/videos/${video.id}`} className="card-title clamp-2 video-title" title={video.title}>
          {video.title}
        </Link>
        <div className="meta-line">
          <span>{video.game || "jogo não identificado"}</span>
          {projectName && <span>{projectName}</span>}
          <span>{fmtRelative(video.created_at)}</span>
        </div>
        {video.status === "failed" && video.error && (
          <p className="small text-danger clamp-2" title={video.error}>
            {video.error}
          </p>
        )}
      </div>
      <div className="card-foot">
        {processing ? (
          <span className="small soft">
            {stageLabel(video) || "Na fila"} · <span className="mono">{fmtPercent(video.progress)}</span>
          </span>
        ) : (
          <span className="soft video-count">{clipCount === 1 ? "1 corte" : `${clipCount} cortes`}</span>
        )}
        {pendingReview > 0 && <Badge tone="warn">{pendingReview} para revisar</Badge>}
      </div>
    </article>
  );
}

function UploadRow({ item }: { item: UploadItem }) {
  const uploads = useUploads();
  const frac = item.total > 0 ? item.loaded / item.total : 0;
  return (
    <li className="upload-row">
      <div className="upload-line">
        <Icon name="upload" size={16} className="upload-icon" />
        <span className="clamp-1 strong upload-name" title={item.file.name}>
          {item.file.name}
        </span>
        {item.status === "uploading" && (
          <span className="mono soft upload-bytes">
            {fmtBytes(item.loaded)} de {fmtBytes(item.total)} ({fmtPercent(frac)})
          </span>
        )}
        {item.status === "waiting" && <Badge>Na fila</Badge>}
        {item.status === "done" && <Badge tone="ok">Enviado</Badge>}
        {item.status === "cancelled" && <Badge>Cancelado</Badge>}
        {item.status === "error" && <Badge tone="danger">Falhou</Badge>}
        <span className="upload-actions">
          {(item.status === "uploading" || item.status === "waiting") && (
            <Button size="sm" variant="ghost" onClick={() => uploads.cancel(item.id)}>
              Cancelar envio
            </Button>
          )}
          {(item.status === "error" || item.status === "cancelled") && (
            <Button size="sm" icon="refresh" onClick={() => uploads.retry(item.id)}>
              Tentar de novo
            </Button>
          )}
          {item.status === "error" && item.duplicate && (
            <Button size="sm" onClick={() => uploads.retry(item.id, true)}>
              Enviar mesmo assim
            </Button>
          )}
          {item.status === "done" && item.video && (
            <Link to={`/videos/${item.video.id}`} className="link-btn">
              Abrir vídeo
            </Link>
          )}
        </span>
      </div>
      {item.status === "uploading" && <Progress value={frac} label={`Envio de ${item.file.name}`} />}
      {item.error && <p className="small text-danger break">{item.error}</p>}
    </li>
  );
}

export function LibraryPage() {
  const [params, setParams] = useSearchParams();
  const uploads = useUploads();
  const projectId = Number(params.get("projeto")) || null;
  const tab = params.get("aba") === "cortes" ? "cortes" : "videos";
  const approval = params.get("aprovacao") ?? "";
  const status = params.get("status") ?? "";
  const wantsAdd = params.get("adicionar") === "1";
  const [adding, setAdding] = useState(wantsAdd);
  const [query, setQuery] = useState("");

  const setParam = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params);
    for (const [k, v] of Object.entries(changes)) {
      if (v) next.set(k, v);
      else next.delete(k);
    }
    setParams(next, { replace: true });
  };
  // ?adicionar=1 abre o diálogo (atalho do painel; no desktop, também vídeos soltos na janela) e sai do endereço
  useEffect(() => {
    if (!wantsAdd) return;
    setAdding(true);
    setParam({ adicionar: null });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantsAdd]);

  const projects = usePolling(api.projects, []);
  const videos = usePolling(() => api.videos(projectId), [projectId], {
    active: (list) => list.some((v) => v.status === "processing" || v.status === "queued"),
  });
  const clips = usePolling(() => api.clips({ project_id: projectId, approval, status }), [projectId, approval, status], {
    enabled: tab === "cortes",
    active: (list) => list.some((c) => c.status === "rendering"),
  });
  // cortes prontos que esperam revisão, por vídeo (etiqueta "N para revisar" no cartão)
  const pendingReview = usePolling(() => api.clips({ project_id: projectId, approval: "pending", status: "rendered" }), [projectId], {
    enabled: tab === "videos",
  });

  const reloadVideos = videos.reload;
  useEffect(() => {
    if (uploads.completed > 0) void reloadVideos();
  }, [uploads.completed, reloadVideos]);

  const projectNames = useMemo(() => new Map((projects.data ?? []).map((p) => [p.id, p.name])), [projects.data]);
  const pendingByVideo = useMemo(() => {
    const map = new Map<number, number>();
    for (const c of pendingReview.data ?? []) map.set(c.video_id, (map.get(c.video_id) ?? 0) + 1);
    return map;
  }, [pendingReview.data]);
  const videoCount = videos.data?.length ?? 0;
  // a contagem de cortes vem da lista da aba quando ela está carregada; antes disso, da soma dos vídeos
  const clipCount = clips.data ? clips.data.length : videos.data && !approval && !status ? videos.data.reduce((n, v) => n + (v.clip_count ?? 0), 0) : undefined;

  const needle = fold(query.trim());
  const shownVideos = useMemo(() => (videos.data ?? []).filter((v) => !needle || fold(`${v.title} ${v.game}`).includes(needle)), [videos.data, needle]);
  const shownClips = useMemo(() => (clips.data ?? []).filter((c) => !needle || fold(`${c.title} ${c.kind_label}`).includes(needle)), [clips.data, needle]);
  const emptyWithCta = tab === "videos" && !!videos.data && videoCount === 0;

  const noMatch = (
    <Empty
      compact
      title={`Nada encontrado para “${query.trim()}”.`}
      action={
        <Button size="sm" variant="ghost" icon="x" onClick={() => setQuery("")}>
          Limpar busca
        </Button>
      }
    >
      A busca procura no título{tab === "videos" ? " e no jogo" : " e no tipo de momento"}.
    </Empty>
  );

  return (
    <div className="stack-lg">
      <PageHeader
        title="Biblioteca"
        description="Vídeos originais e os cortes gerados a partir deles."
        actions={
          <>
            <OpenReadyFolder />
            <Button variant={emptyWithCta ? "default" : "primary"} icon="plus" onClick={() => setAdding(true)} disabled={!projects.data} title="Adicionar vídeo (Ctrl+O)">
              Adicionar vídeo
            </Button>
          </>
        }
      />

      {uploads.items.length > 0 && (
        <Panel
          title="Envios"
          actions={
            uploads.items.some((it) => it.status === "done" || it.status === "error" || it.status === "cancelled") && (
              <Button size="sm" variant="ghost" onClick={uploads.clearFinished}>
                Limpar concluídos
              </Button>
            )
          }
        >
          <ul className="list">
            {uploads.items.map((item) => (
              <UploadRow key={item.id} item={item} />
            ))}
          </ul>
        </Panel>
      )}

      <div className="library-head">
        <div className="library-bar">
          <Tabs
            label="Conteúdo da biblioteca"
            value={tab}
            onChange={(t) => setParam({ aba: t === "cortes" ? "cortes" : null })}
            tabs={[
              { id: "videos", label: "Vídeos", icon: "film", count: videos.data ? videoCount : undefined },
              { id: "cortes", label: "Cortes", icon: "scissors", count: clipCount },
            ]}
          />
          {/* os filtros agem sobre o conteúdo da aba, por isso ficam na mesma barra */}
          <div className="library-tools">
            <span className="input-affix library-search">
              <Icon name="search" size={14} className="input-prefix" />
              <input
                className="input"
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Escape" && query) {
                    e.stopPropagation();
                    setQuery("");
                  }
                }}
                placeholder="Buscar por título"
                aria-label="Buscar por título"
              />
            </span>
            <Select className="library-select" value={projectId ? String(projectId) : ""} onChange={(v) => setParam({ projeto: v || null })} aria-label="Projeto" title="Projeto">
              <option value="">Todos os projetos</option>
              {(projects.data ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {p.name}
                </option>
              ))}
            </Select>
          </div>
        </div>
        {tab === "cortes" && (
          <div className="library-subfilters">
            <Select className="library-select-sm" value={approval} onChange={(v) => setParam({ aprovacao: v || null })} aria-label="Revisão" title="Revisão">
              <option value="">Revisão: qualquer</option>
              {Object.entries(APPROVAL).map(([k, v]) => (
                <option key={k} value={k}>
                  Revisão: {v.label}
                </option>
              ))}
            </Select>
            <Select className="library-select-sm" value={status} onChange={(v) => setParam({ status: v || null })} aria-label="Render" title="Render">
              <option value="">Render: qualquer</option>
              {Object.entries(CLIP_STATUS).map(([k, v]) => (
                <option key={k} value={k}>
                  Render: {v.label}
                </option>
              ))}
            </Select>
            {(approval || status) && (
              <Button size="sm" variant="ghost" icon="x" onClick={() => setParam({ aprovacao: null, status: null })}>
                Limpar filtros
              </Button>
            )}
          </div>
        )}
      </div>

      {tab === "videos" &&
        (videos.error && !videos.data ? (
          <LoadError message={videos.error} onRetry={videos.reload} />
        ) : !videos.data ? (
          <Skeleton variant="cards" count={4} />
        ) : videoCount === 0 ? (
          <Empty
            title={projectId ? "Nenhum vídeo neste projeto" : "Nenhum vídeo ainda"}
            icon="film"
            action={
              <Button variant="primary" icon="plus" onClick={() => setAdding(true)}>
                Adicionar vídeo
              </Button>
            }
          >
            {isDesktop
              ? "Escolha as gravações neste computador (ou arraste os arquivos para a janela) ou cole um link direto para o arquivo. O processamento começa sozinho."
              : "Envie uma gravação, cole um link direto para o arquivo ou aponte um caminho deste computador. O processamento começa sozinho."}
          </Empty>
        ) : shownVideos.length === 0 ? (
          noMatch
        ) : (
          <div className="cards">
            {shownVideos.map((v) => (
              <VideoCard key={v.id} video={v} projectName={projectId ? undefined : projectNames.get(v.project_id)} pendingReview={pendingByVideo.get(v.id) ?? 0} />
            ))}
          </div>
        ))}

      {tab === "cortes" &&
        (clips.error && !clips.data ? (
          <LoadError message={clips.error} onRetry={clips.reload} />
        ) : !clips.data ? (
          <Skeleton variant="clips" count={6} />
        ) : clips.data.length === 0 ? (
          <Empty title="Nenhum corte com esses filtros" icon="scissors">
            Os cortes aparecem depois que um vídeo termina a etapa de seleção. Mude os filtros ou abra um vídeo para criar um corte manual.
          </Empty>
        ) : shownClips.length === 0 ? (
          noMatch
        ) : (
          <div className="clip-grid">
            {shownClips.map((c) => (
              <ClipCard key={c.id} clip={c} onChanged={clips.reload} showVideoLink />
            ))}
          </div>
        ))}

      {adding && projects.data && (
        <AddVideoDialog
          projects={projects.data}
          defaultProjectId={projectId}
          onClose={() => setAdding(false)}
          onImported={() => {
            setAdding(false);
            void videos.reload();
          }}
        />
      )}
    </div>
  );
}
