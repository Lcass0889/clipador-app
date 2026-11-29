// Momentos marcados, sugestões do chat e partes de uma gravação. Usado na gravação em andamento, no painel
// "Live encerrada" e nas gravações anteriores.
import { useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, type LiveMark, type LiveSegment, type LiveSession, type LiveVideo } from "../../api";
import { useToast } from "../../components/Feedback";
import { Icon } from "../../components/Icon";
import { VideoStatusBadge } from "../../components/status";
import { Badge, Button, IconButton, Progress } from "../../components/ui";
import { fmtClock, fmtPercent } from "../../format";
import { useBusy } from "../../hooks/useBusy";
import { LABEL_MAX, chatSuggestions, markStatus, presetLabel } from "./shared";

const STAGE: Record<string, string> = {
  ingest: "preparando",
  transcribe: "transcrevendo",
  analyze: "analisando",
  select: "escolhendo o trecho",
  render: "renderizando",
};

export function VideoCell({ video }: { video: LiveVideo }) {
  const running = video.status === "processing" || video.status === "queued";
  return (
    <span className="rec-row-video">
      <VideoStatusBadge video={video} />
      {running && video.status === "processing" && (
        <span className="rec-row-progress" title={STAGE[video.stage] ?? video.stage}>
          <span className="small muted">{STAGE[video.stage] ?? video.stage}</span>
          <Progress value={video.progress} label={`Progresso de ${video.title}`} />
          <span className="small mono muted">{fmtPercent(video.progress)}</span>
        </span>
      )}
      {video.clips > 0 && (
        <span className="small muted">
          {video.clips_ready}/{video.clips} {video.clips === 1 ? "corte" : "cortes"}
        </span>
      )}
      <Link to={`/videos/${video.id}`} className="small">
        Abrir
      </Link>
    </span>
  );
}

// ---------------------------------------------------------------------------- momentos
export function MarkList({ live, onChanged, emptyText }: { live: LiveSession; onChanged: () => void; emptyText: string }) {
  const videos = useMemo(() => new Map((live.videos ?? []).map((v) => [v.id, v])), [live.videos]);
  // mais nova primeiro; sugestões ignoradas e ainda não aceitas ficam fora (têm bloco próprio)
  const marks = useMemo(
    () => live.marks.filter((m) => !["suggested", "dismissed"].includes(markStatus(m))).sort((a, b) => b.t - a.t || b.n - a.n),
    [live.marks],
  );
  if (marks.length === 0) return <p className="small muted">{emptyText}</p>;
  return (
    <ul className="rec-rows rec-rows-scroll" aria-label="Momentos marcados, o mais novo primeiro">
      {marks.map((m) => (
        <MarkRow key={m.n} sessionId={live.id} mark={m} video={m.video_id ? videos.get(m.video_id) : undefined} onChanged={onChanged} />
      ))}
    </ul>
  );
}

const SOURCE: Record<string, string> = { key: "pela tecla", panel: "pelo painel", tray: "pela bandeja", chat: "sugestão do chat" };

function MarkRow({ sessionId, mark, video, onChanged }: { sessionId: number; mark: LiveMark; video?: LiveVideo; onChanged: () => void }) {
  const busy = useBusy();
  const status = markStatus(mark);
  const cancelled = status === "cancelled";
  const editableTimes = status === "waiting";
  const title = [`Marcado ${SOURCE[mark.source ?? "key"] ?? ""}`, `Recorte: ${presetLabel(mark)}`].join("\n");

  const remove = () =>
    void busy
      .run("del", () => api.deleteLiveMark(sessionId, mark.n), editableTimes ? "Momento desfeito: o recorte não vai sair." : "Momento excluído. O vídeo já criado continua na biblioteca.")
      .then(onChanged);

  return (
    <li className={`rec-row rec-mark ${cancelled ? "is-cancelled" : ""}`}>
      <span title={title} className="rec-mark-icon">
        <Icon name={mark.source === "chat" ? "spark" : "flag"} size={14} />
      </span>
      <span className="mono rec-row-time">{fmtClock(mark.t)}</span>
      <span className="rec-mark-body">
        <span className="rec-mark-top">
          <MarkLabel sessionId={sessionId} mark={mark} disabled={cancelled} onChanged={onChanged} />
          <span className="small muted" title="Quanto do vídeo entra antes e depois do instante marcado">
            {presetLabel(mark)}
          </span>
        </span>
        <span className="rec-row-main">
          {cancelled ? (
            <Badge>desfeito</Badge>
          ) : status === "waiting" ? (
            <Badge tone="info" title="O recorte começa ~30 s depois da marca; o corte fica pronto em alguns minutos">
              esperando o recorte
            </Badge>
          ) : status === "failed" ? (
            <span className="small" title={mark.error}>
              <Badge tone="danger">falhou</Badge> {mark.error ? `${mark.error} O lance entra na seleção da parte.` : "O lance entra na seleção da parte."}
            </span>
          ) : video ? (
            <>
              {status === "clip_ready" && <Badge tone="ok">corte pronto</Badge>}
              <VideoCell video={video} />
            </>
          ) : status === "clip_ready" ? (
            <Badge tone="ok">corte pronto</Badge>
          ) : mark.video_id ? (
            <span className="small muted">vídeo excluído</span>
          ) : (
            <Badge tone="info">recortando</Badge>
          )}
        </span>
      </span>
      {!cancelled && (
        <IconButton
          icon="trash"
          size="sm"
          label={editableTimes ? `Desfazer o momento de ${fmtClock(mark.t)}` : `Excluir o momento de ${fmtClock(mark.t)}`}
          title={editableTimes ? "Desfazer: o recorte deste momento não sai" : "Excluir o momento (o vídeo já criado fica na biblioteca)"}
          disabled={busy.is("del")}
          onClick={remove}
        />
      )}
    </li>
  );
}

/** Rótulo do momento, editável ali mesmo: clique, digite e Enter (Esc desiste). */
function MarkLabel({ sessionId, mark, disabled, onChanged }: { sessionId: number; mark: LiveMark; disabled: boolean; onChanged: () => void }) {
  const toast = useToast();
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(mark.label ?? "");
  const [saving, setSaving] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  useEffect(() => {
    if (!editing) setText(mark.label ?? "");
  }, [mark.label, editing]);
  useEffect(() => {
    if (editing) inputRef.current?.select();
  }, [editing]);

  async function save() {
    const next = text.trim().slice(0, LABEL_MAX); // o motor guarda até 80 (P12)
    setEditing(false);
    if (next === (mark.label ?? "")) return;
    setSaving(true);
    try {
      await api.patchLiveMark(sessionId, mark.n, { label: next });
      onChanged();
    } catch (e) {
      setText(mark.label ?? "");
      toast.error(e);
    } finally {
      setSaving(false);
    }
  }

  if (editing) {
    return (
      <input
        ref={inputRef}
        className="input rec-mark-input"
        value={text}
        maxLength={LABEL_MAX}
        placeholder="Ex.: clutch, briga, susto"
        aria-label={`Rótulo do momento de ${fmtClock(mark.t)}`}
        onChange={(e) => setText(e.target.value)}
        onBlur={() => void save()}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            void save();
          } else if (e.key === "Escape") {
            e.preventDefault();
            e.stopPropagation();
            setText(mark.label ?? "");
            setEditing(false);
          }
        }}
      />
    );
  }
  const label = saving ? text : mark.label;
  return (
    <button
      type="button"
      className={`rec-mark-label ${label ? "" : "is-empty"}`}
      disabled={disabled || saving}
      onClick={() => setEditing(true)}
      title={disabled ? undefined : "Clique para dar um nome a este momento (ajuda a IA no título)"}
    >
      {label || (disabled ? "sem rótulo" : "+ rótulo")}
    </button>
  );
}

// ---------------------------------------------------------------------------- sugestões do chat
export function ChatSuggestions({ live, onChanged }: { live: LiveSession; onChanged: () => void }) {
  const busy = useBusy();
  const list = useMemo(() => chatSuggestions(live).sort((a, b) => b.t - a.t), [live]);
  if (list.length === 0) return null;
  return (
    <section className="rec-suggestions" aria-label="Sugestões do chat">
      <h3 className="rec-detail-title">O chat reagiu aqui ({list.length})</h3>
      <ul className="rec-rows rec-rows-scroll">
        {list.map((m) => (
          <li key={m.n} className="rec-row">
            <Icon name="spark" size={14} />
            <span className="mono rec-row-time">{fmtClock(m.t)}</span>
            <span className="rec-row-main small">
              {m.label || m.reason || "Pico no chat"}
              {!m.reason && m.score != null && m.score > 0 && (
                <span className="muted mono" title="Força da reação do chat comparada com o normal desta live">
                  {" "}
                  · {m.score.toLocaleString("pt-BR", { maximumFractionDigits: 1 })}×
                </span>
              )}
            </span>
            <span className="rec-actions-spacer" />
            <Button
              size="sm"
              variant="primary"
              className="is-soft"
              icon="scissors"
              aria-label={`Cortar o lance de ${fmtClock(m.t)}`}
              busy={busy.is(`ok${m.n}`)}
              onClick={() =>
                void busy.run(`ok${m.n}`, () => api.acceptLiveMark(live.id, m.n), `Cortando o lance de ${fmtClock(m.t)}.`).then(onChanged)
              }
            >
              Cortar agora
            </Button>
            <Button size="sm" variant="ghost" aria-label={`Ignorar a sugestão de ${fmtClock(m.t)}`} busy={busy.is(`no${m.n}`)} onClick={() => void busy.run(`no${m.n}`, () => api.dismissLiveMark(live.id, m.n)).then(onChanged)}>
              Ignorar
            </Button>
          </li>
        ))}
      </ul>
    </section>
  );
}

// ---------------------------------------------------------------------------- partes
const SEG_STATE: Record<LiveSegment["state"], { label: string; tone: "info" | "neutral" | "danger" }> = {
  open: { label: "gravando", tone: "info" },
  processing: { label: "preparando", tone: "info" },
  closed: { label: "pronta", tone: "neutral" },
  discarded: { label: "descartada", tone: "neutral" },
};

export function SegmentList({ live }: { live: LiveSession }) {
  const videos = useMemo(() => new Map((live.videos ?? []).map((v) => [v.id, v])), [live.videos]);
  const segs = live.segments.filter((s) => s.state !== "discarded");
  if (segs.length === 0) return <p className="small muted">A primeira parte aparece em instantes.</p>;
  return (
    <ul className="rec-rows rec-rows-scroll">
      {segs.map((s) => (
        <SegmentRow key={s.index} seg={s} video={s.video_id ? videos.get(s.video_id) : undefined} />
      ))}
    </ul>
  );
}

function SegmentRow({ seg, video }: { seg: LiveSegment; video?: LiveVideo }) {
  const s = SEG_STATE[seg.state];
  return (
    <li className="rec-row">
      <Icon name="film" size={14} />
      <span className="mono rec-row-time">
        {fmtClock(seg.start)}
        {seg.duration > 0 ? `–${fmtClock(seg.start + seg.duration)}` : ""}
      </span>
      <span className="rec-row-main">
        {seg.damaged && (
          <Badge tone="warn" title="Um pedaço desta parte se perdeu na gravação">
            com falha
          </Badge>
        )}
        {seg.error ? (
          <span className="small">
            <Badge tone="danger">falhou</Badge> {seg.error}
          </span>
        ) : video ? (
          <VideoCell video={video} />
        ) : (
          <Badge tone={s.tone}>{seg.state === "closed" && !seg.video_id ? "sem vídeo" : s.label}</Badge>
        )}
      </span>
    </li>
  );
}

/** Momentos e partes lado a lado, como nas gravações anteriores. */
export function SessionDetail({ live, onChanged }: { live: LiveSession; onChanged: () => void }) {
  return (
    <div className="rec-detail">
      <section>
        <h3 className="rec-detail-title">Momentos marcados</h3>
        <MarkList live={live} onChanged={onChanged} emptyText="Nenhum momento marcado nesta gravação." />
      </section>
      <section>
        <h3 className="rec-detail-title">Partes</h3>
        <SegmentList live={live} />
      </section>
    </div>
  );
}
