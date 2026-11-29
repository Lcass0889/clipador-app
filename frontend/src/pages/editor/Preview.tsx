// Prévia do arquivo renderizado: 9:16 com as áreas que a interface das plataformas cobre, ou 16:9 nos cortes horizontais.
import { useState } from "react";
import { media, type ClipFull } from "../../api";
import { Icon } from "../../components/Icon";
import { Badge, Button, Checkbox, Notice, Progress } from "../../components/ui";
import { fmtClock, fmtDateTime, fmtPercent } from "../../format";
import type { Draft } from "./draft";

interface Props {
  clip: ClipFull;
  draft: Draft;
  modified: boolean;
  rendering: boolean;
  busyRender: boolean;
  busyCancel: boolean;
  /** Motivo pelo qual não dá para renderizar (arquivo original ausente); desabilita os botões de render. */
  renderBlocked?: string;
  /** Corte longo 16:9: palco largo e sem as áreas seguras dos vídeos verticais. */
  horizontal?: boolean;
  onRender: () => void;
  onCancel: () => void;
}

export function Preview({ clip, draft, modified, rendering, busyRender, busyCancel, renderBlocked, horizontal, onRender, onCancel }: Props) {
  const blocked = renderBlocked != null;
  const [safe, setSafe] = useState(false);
  const job = clip.job;
  const captions = draft.plan.captions;
  const captionY = captions?.enabled !== false && captions?.style !== "none" ? (captions?.position ?? 0.68) : null;
  const hookY = draft.plan.hook?.text ? (draft.plan.hook.position ?? 0.15) : null;
  // a prévia mostra o último render: com edição pendente (salva ou não) ela está atrasada em relação ao rascunho
  const stale = clip.has_output && (modified || clip.dirty);
  const staleText = modified ? "Salve para guardar a edição. A prévia só muda depois de renderizar." : "As alterações salvas só aparecem depois de um novo render.";

  return (
    <div className="preview">
      <p className="preview-caption">Corte renderizado</p>
      {stale && <span className="sr-only">Render anterior. {staleText}</span>}
      <div className={`player-stage ${horizontal ? "player-stage-wide" : ""}`}>
        {clip.has_output ? (
          <video
            key={clip.rendered_at ?? "v"}
            src={media.clipFile(clip.id, clip.rendered_at)}
            poster={clip.has_cover ? media.clipCover(clip.id, clip.rendered_at) : undefined}
            controls
            controlsList="nodownload"
            disablePictureInPicture
            playsInline
            preload="metadata"
          />
        ) : (
          <div className="player-empty">
            <Icon name="film" size={24} />
            <p>{rendering ? "Renderizando pela primeira vez" : "Este corte ainda não foi renderizado"}</p>
          </div>
        )}
        {safe && !horizontal && (
          <div className="safe" aria-hidden="true">
            <div className="safe-zone safe-top">
              <span>topo: nome e busca</span>
            </div>
            <div className="safe-zone safe-right">
              <span>botões</span>
            </div>
            <div className="safe-zone safe-bottom">
              <span>rodapé: legenda do post e áudio</span>
            </div>
            {captionY != null && (
              <div className="safe-guide" style={{ top: `${captionY * 100}%` }}>
                <span>legenda</span>
              </div>
            )}
            {hookY != null && (
              <div className="safe-guide" style={{ top: `${hookY * 100}%` }}>
                <span>gancho</span>
              </div>
            )}
          </div>
        )}
        {stale && (
          <span className="stage-flag" aria-hidden="true" title={staleText}>
            <Badge tone="warn">Render anterior</Badge>
          </span>
        )}
      </div>

      {rendering && (
        <div className="render-status" role="status">
          <div className="row-between">
            <span className="strong">{job?.status === "running" ? job.stage || "Renderizando" : "Na fila de render"}</span>
            <span className="row">
              {job?.status === "running" && <span className="mono soft">{fmtPercent(job.progress)}</span>}
              <Button size="sm" busy={busyCancel} disabled={job?.cancel_requested} onClick={onCancel}>
                {job?.cancel_requested ? "Cancelando" : "Cancelar render"}
              </Button>
            </span>
          </div>
          <Progress value={job?.status === "running" ? job.progress : null} label="Progresso do render" />
        </div>
      )}
      {!rendering && clip.status === "failed" && (
        <Notice tone="danger" title="O render falhou" action={<Button size="sm" icon="refresh" busy={busyRender} disabled={blocked} title={renderBlocked} onClick={onRender}>Renderizar de novo</Button>}>
          {clip.error || job?.error || "Sem detalhes."}
        </Notice>
      )}
      {!rendering && clip.dirty && !modified && (
        <Notice tone="warn" title="Desatualizado — renderize de novo" action={<Button size="sm" icon="play" busy={busyRender} disabled={blocked} title={renderBlocked} onClick={onRender}>Renderizar</Button>}>
          O arquivo abaixo ainda é o render anterior. As alterações salvas só aparecem depois de um novo render.
        </Notice>
      )}
      {modified && !clip.has_output && <p className="small muted">Salve para guardar a edição. A prévia só aparece depois de renderizar.</p>}
      {horizontal ? (
        <p className="small muted">Corte horizontal 16:9, para o YouTube. A miniatura e o título fazem o papel do gancho.</p>
      ) : (
        <Checkbox label="Mostrar áreas seguras das plataformas" checked={safe} onChange={setSafe} hint="Topo 10%, rodapé 20% e faixa direita de 12% costumam ficar cobertos por botões e textos." />
      )}

      {!rendering && !clip.has_output && clip.status !== "failed" && (
        <Button icon="play" busy={busyRender} disabled={blocked} title={renderBlocked} onClick={onRender}>
          Renderizar
        </Button>
      )}

      {clip.has_output && (
        <dl className="kv preview-facts">
          <dt>Duração final</dt>
          <dd className="mono">{fmtClock(clip.output_duration)}</dd>
          <dt>Renderizado em</dt>
          <dd className="mono">{fmtDateTime(clip.rendered_at)}</dd>
        </dl>
      )}
    </div>
  );
}
