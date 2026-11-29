import { Link } from "react-router-dom";
import { api, media, type Clip } from "../api";
import { approvedMessage, fmtClock, fmtNumber, isHorizontalClip } from "../format";
import { useMeta } from "../hooks/context";
import { useBusy } from "../hooks/useBusy";
import { useConfirm } from "./Feedback";
import { Icon } from "./Icon";
import { ClipBadges, ClipPostingList } from "./status";
import { Button, ButtonLink, Thumb } from "./ui";

/**
 * Cartão de corte: capa 9:16 (o corte horizontal aparece inteiro dentro da mesma caixa, com a etiqueta "16:9"),
 * nota e duração sobre a capa, por que foi escolhido, perfil e layout, e as ações de revisão.
 */
export function ClipCard({ clip, onChanged, showVideoLink }: { clip: Clip; onChanged: () => void; showVideoLink?: boolean }) {
  const meta = useMeta();
  const busy = useBusy();
  const confirm = useConfirm();
  const rendered = clip.status === "rendered" && clip.has_output;
  const canApprove = rendered && !clip.dirty && clip.approval !== "approved";
  const wide = isHorizontalClip(clip);
  const title = clip.title || `Corte ${clip.id}`;
  const layoutName = clip.layout && !wide ? (meta.layouts[clip.layout] ?? clip.layout) : "";
  // perfil e layout numa linha; os motivos ficam na dica
  const whyTitle = [
    clip.profile_name && `Perfil: ${clip.profile_name}${clip.profile_reason ? ` (${clip.profile_reason})` : ""}`,
    layoutName && `Layout: ${layoutName}${clip.layout_reason ? ` (${clip.layout_reason})` : ""}`,
  ]
    .filter(Boolean)
    .join("\n");

  const reject = async () => {
    const ok = await confirm({
      title: "Rejeitar corte",
      message: "O corte fica marcado como rejeitado e as publicações dele que estiverem agendadas ou aguardando aprovação são canceladas.",
      confirmLabel: "Rejeitar",
      danger: true,
    });
    if (ok) void busy.run("reject", () => api.rejectClip(clip.id), "Corte rejeitado.").then(onChanged);
  };

  return (
    <article className={`clip-card ${wide ? "is-wide" : ""}`}>
      <Link to={`/clips/${clip.id}`} className="clip-cover" aria-label={`Abrir editor do corte ${clip.title || clip.id}`}>
        <Thumb src={clip.has_cover ? media.clipCover(clip.id, clip.rendered_at) : null} alt="" ratio="9 / 16" icon="scissors" />
        {clip.score > 0 && (
          <span className="media-tag media-tl clip-score" title="Nota de seleção calculada pelo Clipador (0 a 100)">
            <span className="sr-only">nota </span>
            {fmtNumber(clip.score)}
          </span>
        )}
        {wide && (
          <span className={`media-tag ${clip.score > 0 ? "media-tr" : "media-tl"}`} aria-hidden="true">
            16:9
          </span>
        )}
        <span className="media-tag media-br clip-time">{fmtClock(clip.output_duration || clip.duration)}</span>
      </Link>
      <div className="clip-body">
        <Link to={`/clips/${clip.id}`} className="card-title clamp-2 clip-title" title={title}>
          {title}
        </Link>
        <ClipBadges clip={clip} />
        <div className="meta-line">
          {clip.kind_label && <span>{clip.kind_label}</span>}
          <span className="mono">
            {fmtClock(clip.start)} a {fmtClock(clip.end)}
          </span>
          {clip.score <= 0 && <span>corte manual</span>}
          {showVideoLink && <Link to={`/videos/${clip.video_id}`}>vídeo de origem</Link>}
        </div>
        {clip.reason && (
          <p className="clip-reason clamp-2" title={clip.reason}>
            {clip.reason}
          </p>
        )}
        {(clip.profile_name || layoutName || clip.variant_label) && (
          <div className="meta-line clip-why" title={whyTitle || undefined}>
            {clip.profile_name && <span>{clip.profile_name}</span>}
            {layoutName && <span>{layoutName}</span>}
            {clip.variant_label && <span>Variação: {clip.variant_label}</span>}
          </div>
        )}
        <ClipPostingList posting={clip.posting} />
        {clip.error && <p className="text-danger small break">{clip.error}</p>}
      </div>
      <div className="clip-actions">
        {canApprove && (
          <Button
            size="sm"
            variant="primary"
            className="is-soft"
            icon="check"
            busy={busy.is("approve")}
            onClick={() =>
              busy
                .run(
                  "approve",
                  () => api.approveClip(clip.id),
                  approvedMessage,
                )
                .then(onChanged)
            }
          >
            Aprovar
          </Button>
        )}
        <ButtonLink to={`/clips/${clip.id}`} size="sm" icon="edit">
          Abrir editor
        </ButtonLink>
        {(clip.status === "candidate" || clip.status === "failed") && (
          <Button
            size="sm"
            variant="ghost"
            icon="play"
            busy={busy.is("render")}
            onClick={() => busy.run("render", () => api.renderClip(clip.id), "Render colocado na fila.").then(onChanged)}
          >
            Renderizar
          </Button>
        )}
        {clip.approval !== "rejected" && (
          <Button size="sm" variant="ghost" busy={busy.is("reject")} onClick={reject}>
            Rejeitar
          </Button>
        )}
        {rendered && (
          <a href={media.clipDownload(clip.id)} download className="icon-btn icon-btn-sm clip-download" aria-label={`Baixar o corte ${title}`} title="Baixar">
            <Icon name="download" size={14} />
          </a>
        )}
      </div>
    </article>
  );
}
